"""Pairing with a Danfoss app (OTP) and retrieval of the house configuration."""

from __future__ import annotations

import asyncio
import json
import re
import struct
from dataclasses import dataclass, field

from . import dominion as dom
from .errors import DeviSmartError, PairingError, ProtocolError
from .sdg.grid import GridConnection
from .sdg.peer import PairingConnection, PeerConnection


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


@dataclass(frozen=True)
class IconConfig:
    house_name: str
    controller_peer_id: bytes


async def pair_and_fetch_config(grid: GridConnection, otp: str, user_name: str = "Home Assistant") -> HouseConfig:
    """Complete OTP pairing with the phone and download the shared house configuration.

    The phone app must be on the "Share house" screen showing the OTP. After the
    pairing handshake the phone accepts a `dominion-configuration-1.0` connection
    and answers with JSON listing every thermostat (room) and its peer ID.
    """
    return _parse_house(await _pair_and_receive_config(grid, otp, user_name))


async def pair_and_fetch_icon_config(
    grid: GridConnection, otp: str, user_name: str = "Home Assistant", *, ios: bool = False
) -> IconConfig:
    """Pair with the Danfoss Icon app and read the shared controller ID."""
    try:
        return _parse_icon(await _pair_and_receive_config(grid, otp, user_name, ios=ios))
    finally:
        if ios:
            try:
                async with asyncio.timeout(2):
                    await grid.stop_incoming_calls()
            except (DeviSmartError, OSError, TimeoutError):
                # The local callback window is already closed, even if the grid stopped responding.
                pass


async def _pair_and_receive_config(grid: GridConnection, otp: str, user_name: str, *, ios: bool = False) -> bytes:
    async def allow_callback(phone_id: bytes) -> None:
        await grid.expect_incoming_call(phone_id, dom.CONFIG_PROTOCOL_NAME)

    pairing = PairingConnection(grid)
    try:
        phone_id = await pairing.pair(otp, on_peer=allow_callback) if ios else await pairing.pair(otp)
    finally:
        await pairing.close()

    cfg = PeerConnection(grid, timeout=grid.timeout if ios else 30)
    try:
        async with asyncio.timeout(30):
            try:
                if ios:
                    await cfg.accept(await grid.accept_incoming_call(), phone_id)
                else:
                    await cfg.connect(phone_id, dom.CONFIG_PROTOCOL_NAME)
            except DeviSmartError as exc:
                raise PairingError("paired, but could not open the configuration connection") from exc
            request = {
                "phoneName": user_name,
                "phonePublicKey": grid.peer_id_hex,
                "chunkedMessage": True,
            }
            await cfg.send(json.dumps(request).encode())
            return await _receive_json(cfg)
    finally:
        await cfg.close()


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


def _read_object(data: bytes) -> dict:
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError("invalid house configuration") from exc
    if not isinstance(obj, dict):
        raise ProtocolError("expected a house configuration object")
    return obj


def _parse_house(data: bytes) -> HouseConfig:
    obj = _read_object(data)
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
        house_peer_id=(str(obj["housePeerId"]).strip() or None) if obj.get("housePeerId") else None,
        rooms=tuple(rooms),
    )


def _parse_icon(data: bytes) -> IconConfig:
    obj = _read_object(data)
    # An Icon share contains the controller in housePeerId rather than one peer per room.
    raw_peer_id = obj.get("housePeerId")
    peer_id = raw_peer_id.strip() if isinstance(raw_peer_id, str) else ""
    if not re.fullmatch(r"[0-9a-fA-F]{64}", peer_id):
        raise PairingError("the shared configuration does not contain a valid Icon controller ID")
    name = obj.get("houseName")
    return IconConfig(name.strip() if isinstance(name, str) else "", bytes.fromhex(peer_id))
