"""mdglib binary tunnel: a CurveCP variant used by SecureDeviceGrid.

Packet layout (all big-endian):
    2  length (excluding this field)
    4  magic 0xF09F909F
    4  command ("TELL", "WELC", "HELO", "COOK", "VOCH", "REDY", "MESG")
    ...command specific

Handshake (client side):
    TELL ->            (empty)
    <- WELC            server long-term public key
    HELO ->            temp pk, nonce, box(64 zero bytes)         nonce "CurveCP-client-H"
    <- COOK            long nonce, box(server temp pk || cookie)  nonce "CurveCPK"
    VOCH ->            cookie, nonce, box(client pk, long nonce, inner box(temp pk), 0)
    <- REDY            box(payload)                               nonce "CurveCP-server-R"
    MESG <->           box(uint16 len || payload)                 "CurveCP-client-M"/"CurveCP-server-M"
"""

from __future__ import annotations

import asyncio
import logging
import struct

from .. import crypto
from ..errors import ProtocolError
from .framing import read_frame, write_frame

_LOGGER = logging.getLogger(__name__)

MAGIC = 0xF09F909F
HEADER = struct.Struct(">HII")  # length, magic, command
HEADER_SIZE = HEADER.size  # 10

CMD_TELL = int.from_bytes(b"TELL", "big")
CMD_WELC = int.from_bytes(b"WELC", "big")
CMD_HELO = int.from_bytes(b"HELO", "big")
CMD_COOK = int.from_bytes(b"COOK", "big")
CMD_VOCH = int.from_bytes(b"VOCH", "big")
CMD_REDY = int.from_bytes(b"REDY", "big")
CMD_MESG = int.from_bytes(b"MESG", "big")

COOKIE_SIZE = 96
LONG_NONCE_SIZE = 16
HELO_ZERO_BYTES = 64


def _short_nonce(prefix: bytes, value: int) -> bytes:
    assert len(prefix) == 16
    return prefix + struct.pack(">Q", value)


def _long_nonce(prefix: bytes, value: bytes) -> bytes:
    assert len(prefix) + len(value) == 24
    return prefix + value


def _packet(cmd: int, body: bytes) -> bytes:
    return HEADER.pack(8 + len(body), MAGIC, cmd) + body


def _parse(frame: bytes) -> tuple[int, bytes]:
    if len(frame) < HEADER_SIZE:
        raise ProtocolError("MDG packet too short")
    length, magic, cmd = HEADER.unpack_from(frame)
    if magic != MAGIC:
        raise ProtocolError(f"bad MDG magic {magic:#x}")
    if length + 2 != len(frame):
        raise ProtocolError("MDG length mismatch")
    return cmd, frame[HEADER_SIZE:]


def cmd_name(cmd: int) -> str:
    return cmd.to_bytes(4, "big").decode("ascii", "replace")


class MDGTunnel:
    """Encrypted tunnel over an asyncio stream pair.

    One instance per TCP connection. Not safe for concurrent `recv()` callers;
    `send()` is serialised with a lock because the remote hangs up on
    out-of-order nonces.
    """

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        private_key: bytes,
        timeout: float = 10.0,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._sk = private_key
        self._pk = crypto.public_key(private_key)
        self.timeout = timeout
        self._nonce = 0
        self._send_lock = asyncio.Lock()
        self.server_pk: bytes | None = None
        self._temp_pk: bytes | None = None
        self._temp_sk: bytes | None = None
        self._k: bytes | None = None  # beforenm shared key
        self.ready_payload: bytes | None = None

    @property
    def my_peer_id(self) -> bytes:
        return self._pk

    @property
    def peer_id(self) -> bytes | None:
        return self.server_pk

    @property
    def shared_key(self) -> bytes | None:
        return self._k

    def _next_nonce(self) -> int:
        n = self._nonce
        self._nonce += 1
        return n

    async def _send_raw(self, cmd: int, body: bytes) -> None:
        _LOGGER.debug("-> %s (%d bytes)", cmd_name(cmd), len(body))
        await write_frame(self._writer, _packet(cmd, body), self.timeout)

    async def _recv_raw(self) -> tuple[int, bytes]:
        cmd, body = _parse(await read_frame(self._reader, self.timeout))
        _LOGGER.debug("<- %s (%d bytes)", cmd_name(cmd), len(body))
        return cmd, body

    async def handshake(self) -> bytes:
        """Run TELL..REDY. Returns the decrypted REDY payload."""
        self._nonce = 0
        await self._send_raw(CMD_TELL, b"")

        cmd, body = await self._recv_raw()
        if cmd != CMD_WELC or len(body) < crypto.KEY_SIZE:
            raise ProtocolError(f"expected WELC, got {cmd_name(cmd)}")
        self.server_pk = bytes(body[: crypto.KEY_SIZE])

        self._temp_pk, self._temp_sk = crypto.keypair()
        n = self._next_nonce()
        zero_box = crypto.box(
            bytes(HELO_ZERO_BYTES),
            _short_nonce(b"CurveCP-client-H", n),
            self.server_pk,
            self._temp_sk,
        )
        await self._send_raw(CMD_HELO, self._temp_pk + struct.pack(">Q", n) + zero_box)

        cmd, body = await self._recv_raw()
        if cmd != CMD_COOK:
            raise ProtocolError(f"expected COOK, got {cmd_name(cmd)}")
        if (
            len(body)
            != LONG_NONCE_SIZE + crypto.MAC_SIZE + crypto.KEY_SIZE + COOKIE_SIZE
        ):
            raise ProtocolError(f"bad COOK size {len(body)}")
        long_nonce = bytes(body[:LONG_NONCE_SIZE])
        plain = crypto.box_open(
            bytes(body[LONG_NONCE_SIZE:]),
            _long_nonce(b"CurveCPK", long_nonce),
            self.server_pk,
            self._temp_sk,
        )
        server_temp_pk = plain[: crypto.KEY_SIZE]
        cookie = plain[crypto.KEY_SIZE :]
        self._k = crypto.beforenm(server_temp_pk, self._temp_sk)

        # VOCH: vouch for our temporary key with our long-term key
        my_long_nonce = crypto.random_bytes(LONG_NONCE_SIZE)
        inner = crypto.box(
            self._temp_pk,
            _long_nonce(b"CurveCPV", my_long_nonce),
            self.server_pk,
            self._sk,
        )
        vouch_plain = (
            self._pk + my_long_nonce + inner + b"\x00"
        )  # no license certificate
        n = self._next_nonce()
        outer = crypto.box_afternm(
            vouch_plain, _short_nonce(b"CurveCP-client-I", n), self._k
        )
        await self._send_raw(CMD_VOCH, cookie + struct.pack(">Q", n) + outer)

        cmd, body = await self._recv_raw()
        if cmd != CMD_REDY:
            raise ProtocolError(f"expected REDY, got {cmd_name(cmd)}")
        self.ready_payload = self._open_data(body, b"CurveCP-server-R")
        return self.ready_payload

    def _open_data(self, body: bytes, prefix: bytes) -> bytes:
        if self._k is None:
            raise ProtocolError("tunnel not established")
        if len(body) < 8 + crypto.MAC_SIZE:
            raise ProtocolError("data packet too short")
        (n,) = struct.unpack_from(">Q", body)
        return crypto.box_open_afternm(
            bytes(body[8:]), _short_nonce(prefix, n), self._k
        )

    async def send(self, payload: bytes) -> None:
        if self._k is None:
            raise ProtocolError("tunnel not established")
        if len(payload) > 0xFFFF:
            raise ProtocolError("payload too large")
        async with self._send_lock:
            n = self._next_nonce()
            enc = crypto.box_afternm(
                struct.pack(">H", len(payload)) + payload,
                _short_nonce(b"CurveCP-client-M", n),
                self._k,
            )
            await self._send_raw(CMD_MESG, struct.pack(">Q", n) + enc)

    async def recv(self, timeout: float | None = None) -> bytes:
        """Receive one MESG payload. `timeout=None` waits forever."""
        saved = self.timeout
        if timeout is not None:
            self.timeout = timeout
        try:
            cmd, body = await self._recv_raw()
        finally:
            self.timeout = saved
        if cmd != CMD_MESG:
            raise ProtocolError(f"unexpected {cmd_name(cmd)} after handshake")
        plain = self._open_data(body, b"CurveCP-server-M")
        if len(plain) < 2:
            raise ProtocolError("MESG payload too short")
        (ln,) = struct.unpack_from(">H", plain)
        if 2 + ln > len(plain):
            raise ProtocolError("MESG inner length exceeds data")
        return plain[2 : 2 + ln]

    async def close(self) -> None:
        self._writer.close()
        try:
            await asyncio.wait_for(self._writer.wait_closed(), 2)
        except Exception:  # noqa: BLE001 - best effort
            pass
