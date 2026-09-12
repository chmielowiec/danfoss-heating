"""Minimal protobuf (proto2 wire format) encoder/decoder.

Only the handful of message shapes used by the SecureDeviceGrid control
protocol are needed, so a tiny hand-rolled codec avoids a dependency on the
`protobuf` package and generated code.
"""

from __future__ import annotations

import struct
from typing import Any

WT_VARINT = 0
WT_FIXED64 = 1
WT_LEN = 2
WT_FIXED32 = 5


def _write_varint(out: bytearray, value: int) -> None:
    if value < 0:
        value &= (1 << 64) - 1
    while True:
        b = value & 0x7F
        value >>= 7
        if value:
            out.append(b | 0x80)
        else:
            out.append(b)
            return


def _read_varint(data: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if pos >= len(data):
            raise ValueError("truncated varint")
        b = data[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


def encode(fields: list[tuple[int, str, Any]]) -> bytes:
    """Encode a list of (field_number, kind, value).

    kind is one of: 'varint', 'fixed32', 'bytes', 'string', 'message' (pre-encoded bytes).
    """
    out = bytearray()
    for num, kind, value in fields:
        if kind == "varint":
            _write_varint(out, (num << 3) | WT_VARINT)
            _write_varint(out, int(value))
        elif kind == "fixed32":
            _write_varint(out, (num << 3) | WT_FIXED32)
            out += struct.pack("<I", int(value) & 0xFFFFFFFF)
        elif kind in ("bytes", "message"):
            _write_varint(out, (num << 3) | WT_LEN)
            _write_varint(out, len(value))
            out += value
        elif kind == "string":
            enc = str(value).encode()
            _write_varint(out, (num << 3) | WT_LEN)
            _write_varint(out, len(enc))
            out += enc
        else:
            raise ValueError(f"unknown kind {kind}")
    return bytes(out)


def decode(data: bytes) -> dict[int, list[tuple[int, Any]]]:
    """Decode into {field_number: [(wire_type, value), ...]}."""
    fields: dict[int, list[tuple[int, Any]]] = {}
    pos = 0
    while pos < len(data):
        key, pos = _read_varint(data, pos)
        num, wt = key >> 3, key & 7
        if wt == WT_VARINT:
            val, pos = _read_varint(data, pos)
        elif wt == WT_FIXED64:
            if pos + 8 > len(data):
                raise ValueError("truncated fixed64")
            val = struct.unpack_from("<Q", data, pos)[0]
            pos += 8
        elif wt == WT_LEN:
            ln, pos = _read_varint(data, pos)
            if pos + ln > len(data):
                raise ValueError("truncated length-delimited field")
            val = data[pos : pos + ln]
            pos += ln
        elif wt == WT_FIXED32:
            if pos + 4 > len(data):
                raise ValueError("truncated fixed32")
            val = struct.unpack_from("<I", data, pos)[0]
            pos += 4
        else:
            raise ValueError(f"unsupported wire type {wt}")
        fields.setdefault(num, []).append((wt, val))
    return fields


def get(fields: dict, num: int, default: Any = None) -> Any:
    lst = fields.get(num)
    return lst[-1][1] if lst else default


def get_str(fields: dict, num: int, default: str = "") -> str:
    v = get(fields, num)
    return v.decode(errors="replace") if isinstance(v, (bytes, bytearray)) else default
