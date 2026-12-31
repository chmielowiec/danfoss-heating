"""Peer connections tunnelled through the grid, plus OTP pairing."""

from __future__ import annotations

import asyncio
import logging
import re
import struct
from collections.abc import Awaitable, Callable

from .. import crypto
from ..errors import ConnectionClosed, PairingError, PeerRefused, ProtocolError
from . import control
from .framing import read_frame, write_frame
from .grid import GridConnection
from .mdg import IncomingMDGTunnel, MDGTunnel

_LOGGER = logging.getLogger(__name__)

# DEVISmart quirk: first data packet of a dominion-1.0 session carries a garbage leading byte
_DISCARD_FIRST = {"dominion-1.0": 1}


class PeerConnection:
    def __init__(self, grid: GridConnection, timeout: float | None = None) -> None:
        self._grid = grid
        self.timeout = timeout or grid.timeout
        self._tunnel: MDGTunnel | None = None
        self._discard = 0
        self.peer_id: bytes | None = None
        self.protocol: str | None = None

    @property
    def connected(self) -> bool:
        return self._tunnel is not None

    @property
    def my_peer_id(self) -> bytes:
        return self._grid.public_key

    async def _open_forwarded(self, info: control.PeerInfo, *, incoming_peer: bytes | None = None) -> MDGTunnel:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(info.host, info.port), self.timeout)
        try:
            # Unencrypted forwarding request: tell the relay which tunnel we want
            body = control.forward_request(info.tunnel_id)
            await write_frame(writer, struct.pack(">H", len(body)) + body, self.timeout)
            while True:
                frame = await read_frame(reader, self.timeout)
                if len(frame) < 3:
                    raise ProtocolError("forward reply too short")
                cmd, payload = frame[2], frame[3:]
                if cmd == control.FWD_HOLD:
                    continue
                if cmd == control.FWD_REPLY:
                    sig = control.parse_forward_reply_signature(payload)
                    if sig != control.FORWARD_SIGNATURE:
                        raise ProtocolError(f"bad forward signature {sig!r}")
                    break
                if cmd == control.FWD_ERROR:
                    raise PeerRefused(f"connection refused by peer (code {control.parse_forward_error(payload)})")
                raise ProtocolError(f"unknown forward packet {cmd}")
            if incoming_peer is not None:
                incoming = IncomingMDGTunnel(reader, writer, self._grid.private_key, self.timeout)
                await incoming.accept(incoming_peer)
                return incoming
            tunnel = MDGTunnel(reader, writer, self._grid.private_key, self.timeout)
            await tunnel.handshake()
            return tunnel
        except BaseException:
            writer.close()
            raise

    async def connect(self, peer_id: bytes, protocol: str) -> None:
        if self._tunnel is not None:
            raise ConnectionClosed("already connected")
        info = await self._grid.call_remote(peer_id, protocol)
        _LOGGER.debug("Forwarding to %s via %s:%d", peer_id.hex(), info.host, info.port)
        tunnel = await self._open_forwarded(info)
        if tunnel.server_pk != peer_id:
            await tunnel.close()
            raise ProtocolError("peer identity mismatch during handshake")
        self._tunnel = tunnel
        self.peer_id = peer_id
        self.protocol = protocol
        self._discard = _DISCARD_FIRST.get(protocol, 0)

    async def accept(self, call: control.IncomingCall, peer_id: bytes) -> None:
        """Join an accepted callback and verify the caller's identity inside the tunnel."""
        if self._tunnel is not None:
            raise ConnectionClosed("already connected")
        async with asyncio.timeout(self.timeout):
            self._tunnel = await self._open_forwarded(call.peer, incoming_peer=peer_id)
        self.peer_id = peer_id
        self.protocol = call.protocol
        self._discard = _DISCARD_FIRST.get(call.protocol, 0)

    async def send(self, data: bytes) -> None:
        if self._tunnel is None:
            raise ConnectionClosed("peer not connected")
        await self._tunnel.send(data)

    async def recv(self, timeout: float | None = None) -> bytes:
        if self._tunnel is None:
            raise ConnectionClosed("peer not connected")
        data = await self._tunnel.recv(timeout)
        if self._discard:
            data = data[self._discard :]
            self._discard = 0
        return data

    async def close(self) -> None:
        tunnel, self._tunnel = self._tunnel, None
        if tunnel is not None:
            await tunnel.close()


class PairingConnection(PeerConnection):
    """Challenge-response pairing that proves knowledge of the OTP without sending it."""

    async def pair(self, otp: str, *, on_peer: Callable[[bytes], Awaitable[None]] | None = None) -> bytes:
        """Pair with the peer that generated `otp`; returns that peer's ID."""
        digits = re.sub(r"[^0-9]", "", otp)
        if len(digits) < 7:
            raise PairingError("OTP must contain at least 7 digits")
        server_part = digits[:-3]
        info = await self._grid.pair_remote(server_part)
        tunnel = await self._open_forwarded(info)
        self._tunnel = tunnel
        self.peer_id = tunnel.server_pk
        try:
            if self.peer_id is None:
                raise ProtocolError("pairing tunnel did not identify the phone")
            if on_peer is not None:
                # iOS can call back as soon as the pairing result is sent.
                await on_peer(self.peer_id)
            expected: bytes | None = None
            while True:
                data = await self.recv()
                if not data:
                    raise ProtocolError("empty pairing packet")
                kind, body = data[0], data[1:]
                if kind == 3:  # MSG_PAIRING_CHALLENGE
                    expected = await self._answer_challenge(digits, body)
                elif kind == 5:  # MSG_PAIRING_RESULT
                    if expected is None or body[:32] != expected:
                        raise PairingError("pairing result mismatch")
                    _LOGGER.info("Pairing successful with %s", self.peer_id.hex())
                    return self.peer_id
                else:
                    raise ProtocolError(f"unexpected pairing message {kind}")
        except BaseException:
            await self.close()
            raise

    async def _answer_challenge(self, otp: str, body: bytes) -> bytes:
        if len(body) < 96:
            raise ProtocolError("pairing challenge too short")
        x, nonce, y = body[:32], body[32:64], body[64:96]
        assert self._tunnel is not None and self.peer_id is not None
        inner = crypto.sha512(otp.encode() + self.my_peer_id + self.peer_id)
        key = crypto.sha512(inner + nonce)  # 64 bytes; xsalsa20 uses the first 32
        xor = crypto.xsalsa20_xor(y, nonce[:24], key[:32])
        base = crypto.scalarmult_base(self._tunnel.shared_key)
        p1 = crypto.scalarmult(xor, base)
        salt = crypto.random_bytes(32)
        response_x = crypto.scalarmult(salt, p1)
        p2 = crypto.scalarmult(salt, x)
        response_y = crypto.sha512(crypto.sha512(x) + p2)[:32]
        expected = crypto.sha512(crypto.sha512(response_x) + p2)[:32]
        await self.send(bytes([4]) + response_x + response_y)  # MSG_PAIRING_RESPONSE
        return expected
