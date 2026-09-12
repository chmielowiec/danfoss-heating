"""Pairing with the DEVI app (OTP) and retrieval of the house configuration."""

from __future__ import annotations

import json
import logging
import struct
from dataclasses import dataclass, field

from . import dominion as dom
from .errors import DeviSmartError, PairingError, ProtocolError
from .sdg.grid import GridConnection
from .sdg.peer import PairingConnection, PeerConnection

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Room:
    name: str
    peer_id: str  # hex
    zone: str = ""


@dataclass(frozen=True)
class HouseConfig:
    house_name: str
    house_peer_id: str | None
    rooms: tuple[Room, ...] = field(default_factory=tuple)


async def pair_and_fetch_config(
    grid: GridConnection, otp: str, user_name: str = "Home Assistant"
) -> HouseConfig:
    """Complete OTP pairing with the phone and download the shared house configuration.

    The phone app must be on the "Share house" screen showing the OTP. After the
    pairing handshake the phone accepts a `dominion-configuration-1.0` connection
    and answers with JSON listing every thermostat (room) and its peer ID.
    """
    pairing = PairingConnection(grid)
    phone_id = await pairing.pair(otp)
    await pairing.close()

    cfg = PeerConnection(grid, timeout=30)
    try:
        await cfg.connect(phone_id, dom.CONFIG_PROTOCOL_NAME)
    except DeviSmartError as exc:
        raise PairingError(
            f"paired, but the phone refused the configuration request: {exc}"
        ) from exc
    try:
        request = {
            "phoneName": user_name,
            "phonePublicKey": grid.peer_id_hex,
            "chunkedMessage": True,
        }
        await cfg.send(json.dumps(request).encode())
        data = await _receive_json(cfg)
    finally:
        await cfg.close()
    return _parse_house(data)


async def _receive_json(cfg: PeerConnection) -> bytes:
    buf = bytearray()
    total: int | None = None
    while True:
        chunk = await cfg.recv()
        if total is None:
            # Chunked mode: 4 zero bytes then little-endian total size
            if len(chunk) > 8 and struct.unpack_from(">I", chunk)[0] == 0:
                total = struct.unpack_from("<I", chunk, 4)[0]
                chunk = chunk[8:]
                if total > 1_000_000:
                    raise ProtocolError("configuration too large")
            else:
                total = len(chunk)
        buf += chunk
        if len(buf) >= total:
            return bytes(buf[:total])


def _parse_house(data: bytes) -> HouseConfig:
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"invalid house configuration: {exc}") from exc
    rooms = []
    for r in obj.get("rooms") or []:
        pid = str(r.get("peerId", "")).strip()
        if len(pid) == 64:
            rooms.append(
                Room(
                    name=str(r.get("roomName", "")),
                    peer_id=pid.lower(),
                    zone=str(r.get("zone", "")),
                )
            )
    if not rooms:
        raise PairingError("the shared house contains no DEVIreg Smart thermostats")
    return HouseConfig(
        house_name=str(obj.get("houseName", "")),
        house_peer_id=(str(obj["housePeerId"]).strip() or None)
        if obj.get("housePeerId")
        else None,
        rooms=tuple(rooms),
    )
