"""Master connection to the Danfoss SecureDeviceGrid.

Responsibilities:
  * TCP + MDG handshake to one of the well-known grid servers (randomised order)
  * protocol-version exchange, then periodic PING/PONG keepalive
  * dispatch of MSG_REMOTE_REPLY / MSG_PAIR_REMOTE_REPLY to waiting futures
  * clean failure signalling: every pending request fails, `closed` future resolves
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass

from .. import crypto
from ..errors import ConnectionClosed, DeviSmartError, GridError, ProtocolError
from . import control
from .mdg import MDGTunnel

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Endpoint:
    host: str
    port: int


DANFOSS_GRID = (
    Endpoint("77.66.11.90", 443),
    Endpoint("77.66.11.92", 443),
    Endpoint("5.179.92.180", 443),
    Endpoint("5.179.92.182", 443),
)


class GridConnection:
    def __init__(
        self,
        private_key: bytes,
        *,
        endpoints: tuple[Endpoint, ...] = DANFOSS_GRID,
        timeout: float = 10.0,
        ping_interval: float = 30.0,
        pong_timeout: float = 20.0,
    ) -> None:
        if len(private_key) != crypto.KEY_SIZE:
            raise ValueError("private key must be 32 bytes")
        self.private_key = private_key
        self.public_key = crypto.public_key(private_key)
        self.endpoints = endpoints
        self.timeout = timeout
        self.ping_interval = ping_interval
        self.pong_timeout = pong_timeout

        self._tunnel: MDGTunnel | None = None
        self._reader_task: asyncio.Task | None = None
        self._ping_task: asyncio.Task | None = None
        self._requests: dict[int, asyncio.Future] = {}
        self._next_req = 0
        self._ping_seq = 0
        self._ping_delay: int | None = None
        self._last_ping_sent = 0.0
        self._pong_event = asyncio.Event()
        self.closed: asyncio.Future[Exception | None] = (
            asyncio.get_event_loop().create_future()
        )
        self.endpoint: Endpoint | None = None
        self.last_rtt_ms: int | None = None

    # ------------------------------------------------------------------ state
    @property
    def connected(self) -> bool:
        return self._tunnel is not None and not self.closed.done()

    @property
    def peer_id_hex(self) -> str:
        return self.public_key.hex()

    # ---------------------------------------------------------------- connect
    async def connect(self) -> None:
        if self._tunnel is not None:
            raise DeviSmartError("already connected")
        order = list(self.endpoints)
        random.shuffle(order)
        last_exc: Exception | None = None
        for ep in order:
            try:
                await self._connect_one(ep)
                self.endpoint = ep
                _LOGGER.info(
                    "Connected to grid %s:%d as %s", ep.host, ep.port, self.peer_id_hex
                )
                return
            except (DeviSmartError, OSError, asyncio.TimeoutError) as exc:
                _LOGGER.debug("Grid %s:%d failed: %s", ep.host, ep.port, exc)
                last_exc = exc
        raise GridError(f"could not connect to any grid server: {last_exc}")

    async def _connect_one(self, ep: Endpoint) -> None:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(ep.host, ep.port), self.timeout
        )
        tunnel = MDGTunnel(reader, writer, self.private_key, self.timeout)
        try:
            await tunnel.handshake()
            # Version handshake, mirrors mdglib
            await tunnel.send(control.protocol_version())
            while True:
                msg = await tunnel.recv()
                if not msg:
                    raise ProtocolError("empty grid message")
                if msg[0] == control.MSG_PROTOCOL_VERSION:
                    magic, major, minor = control.parse_protocol_version(msg[1:])
                    if magic != control.PROTOCOL_VERSION_MAGIC:
                        raise ProtocolError(f"bad protocol magic {magic:#x}")
                    if (major, minor) != (
                        control.PROTOCOL_MAJOR,
                        control.PROTOCOL_MINOR,
                    ):
                        raise ProtocolError(
                            f"unsupported grid protocol {major}.{minor}"
                        )
                    break
                _LOGGER.debug("Ignoring grid message %d during setup", msg[0])
        except BaseException:
            await tunnel.close()
            raise
        self._tunnel = tunnel
        loop = asyncio.get_running_loop()
        if self.closed.done():
            self.closed = loop.create_future()
        self._reader_task = loop.create_task(
            self._reader_loop(), name="sdg-grid-reader"
        )
        self._ping_task = loop.create_task(self._ping_loop(), name="sdg-grid-ping")

    # ------------------------------------------------------------------ close
    async def close(self, exc: Exception | None = None) -> None:
        tunnel, self._tunnel = self._tunnel, None
        for t in (self._reader_task, self._ping_task):
            if t is not None and t is not asyncio.current_task():
                t.cancel()
        self._reader_task = self._ping_task = None
        for fut in self._requests.values():
            if not fut.done():
                fut.set_exception(exc or ConnectionClosed("grid connection closed"))
        self._requests.clear()
        if tunnel is not None:
            await tunnel.close()
        if not self.closed.done():
            self.closed.set_result(exc)

    def _fail(self, exc: Exception) -> None:
        if self._tunnel is None:
            return
        _LOGGER.warning("Grid connection lost: %s", exc)
        asyncio.get_running_loop().create_task(self.close(exc))

    # ------------------------------------------------------------------ loops
    async def _reader_loop(self) -> None:
        tunnel = self._tunnel
        assert tunnel is not None
        try:
            while True:
                msg = await tunnel.recv(timeout=None)
                if not msg:
                    raise ProtocolError("empty MESG from grid")
                self._dispatch(msg[0], msg[1:])
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._fail(
                exc if isinstance(exc, DeviSmartError) else ConnectionClosed(repr(exc))
            )

    def _dispatch(self, kind: int, body: bytes) -> None:
        if kind == control.MSG_PONG:
            seq = control.parse_pong(body)
            if seq == self._ping_seq - 1:
                self.last_rtt_ms = int((time.monotonic() - self._last_ping_sent) * 1000)
                self._ping_delay = self.last_rtt_ms
                self._pong_event.set()
        elif kind in (control.MSG_REMOTE_REPLY, control.MSG_PAIR_REMOTE_REPLY):
            reply = control.parse_peer_reply(body)
            fut = self._requests.pop(reply.id, None)
            if fut is None:
                _LOGGER.debug("Reply for unknown request #%d", reply.id)
            elif not fut.done():
                fut.set_result(reply)
        elif kind == control.MSG_INCOMING_CALL:
            _LOGGER.debug("Ignoring incoming call request")
        else:
            _LOGGER.debug("Unhandled grid message type %d", kind)

    async def _ping_loop(self) -> None:
        tunnel = self._tunnel
        assert tunnel is not None
        try:
            while True:
                self._pong_event.clear()
                self._last_ping_sent = time.monotonic()
                await tunnel.send(control.ping(self._ping_seq, self._ping_delay))
                self._ping_seq += 1
                try:
                    await asyncio.wait_for(self._pong_event.wait(), self.pong_timeout)
                except asyncio.TimeoutError:
                    raise ConnectionClosed("grid PONG timeout") from None
                await asyncio.sleep(self.ping_interval)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._fail(
                exc if isinstance(exc, DeviSmartError) else ConnectionClosed(repr(exc))
            )

    # --------------------------------------------------------------- requests
    async def _request(self, build) -> control.PeerReply:
        tunnel = self._tunnel
        if tunnel is None or self.closed.done():
            raise ConnectionClosed("grid not connected")
        req_id = self._next_req
        self._next_req += 1
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._requests[req_id] = fut
        try:
            await tunnel.send(build(req_id))
            return await asyncio.wait_for(fut, self.timeout)
        except asyncio.TimeoutError:
            raise GridError("grid request timed out") from None
        finally:
            self._requests.pop(req_id, None)

    async def call_remote(self, peer_id: bytes, protocol: str) -> control.PeerInfo:
        reply = await self._request(
            lambda i: control.call_remote(i, peer_id.hex(), protocol)
        )
        if reply.result != 0 or reply.peer is None:
            raise GridError(
                f"grid refused connection to {peer_id.hex()} (code {reply.result}); peer offline?"
            )
        return reply.peer

    async def pair_remote(self, otp_server_part: str) -> control.PeerInfo:
        reply = await self._request(lambda i: control.pair_remote(i, otp_server_part))
        if reply.result != 0 or reply.peer is None:
            raise GridError(
                f"grid refused pairing (code {reply.result}); wrong or expired OTP?"
            )
        return reply.peer
