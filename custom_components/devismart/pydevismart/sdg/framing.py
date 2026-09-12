"""Length-prefixed frame I/O shared by all SDG socket protocols."""

from __future__ import annotations

import asyncio
import struct

from ..errors import ConnectionClosed, ProtocolError

MAX_FRAME = 65535


async def read_frame(reader: asyncio.StreamReader, timeout: float) -> bytes:
    """Read one frame: 2-byte big-endian length followed by that many bytes.

    Returns the full frame including the length prefix (the MDG parser wants it).
    """
    try:
        hdr = await asyncio.wait_for(reader.readexactly(2), timeout)
        (length,) = struct.unpack(">H", hdr)
        body = (
            await asyncio.wait_for(reader.readexactly(length), timeout)
            if length
            else b""
        )
    except asyncio.IncompleteReadError as exc:
        raise ConnectionClosed("connection closed by remote") from exc
    except (ConnectionError, OSError) as exc:
        raise ConnectionClosed(f"{type(exc).__name__}: {exc}".rstrip(": ")) from exc
    return hdr + body


async def write_frame(
    writer: asyncio.StreamWriter, frame: bytes, timeout: float
) -> None:
    if len(frame) - 2 > MAX_FRAME:
        raise ProtocolError("frame too large")
    try:
        writer.write(frame)
        await asyncio.wait_for(writer.drain(), timeout)
    except (ConnectionError, OSError) as exc:
        raise ConnectionClosed(f"{type(exc).__name__}: {exc}".rstrip(": ")) from exc
