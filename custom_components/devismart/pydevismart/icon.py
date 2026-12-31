"""One Dominion session for an original Danfoss Icon controller and its rooms."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from math import isfinite
from struct import pack

from . import dominion
from .dominion import Msg, MsgClass
from .errors import DeviSmartError, GridError, ProtocolError
from .manager import GridManager
from .sdg.peer import PeerConnection

_LOGGER = logging.getLogger(__name__)
FIRST_ROOM = 99
LAST_ROOM = 143
ROOM_NAME = 29250
ROOM_TEMPERATURE = 768
ACTIVE_TARGET = 816
ROOM_ERROR_CODE = 1008
ROOM_COMMUNICATION_LOST = 0x0101
ROOM_PRESET = 4106
HEATING_STATE = 4115
OUTPUT_DUTY_CYCLE_SLOW = 4144
ALL_ROOMS = 190
VACATION_SETPOINT = 2955
PRESETS = ("home", "away", "sleep")
SETPOINTS = {"home": 1289, "away": 1290, "sleep": 1291}
PRESET_BY_SETPOINT = {code: preset for preset, code in SETPOINTS.items()}
MIN_TEMPERATURE = 5.0
MAX_TEMPERATURE = 35.0
SETPOINT_CONFIRM_TIMEOUT = 3.0


@dataclass(frozen=True)
class IconRoom:
    number: int
    name: str
    current_temperature: float | None = None
    target_temperature: float | None = None
    reported_target: float | None = None
    preset: str | None = None
    mode: str | None = None
    action: str | None = None
    setpoints: dict[str, float | None] = field(default_factory=dict)
    error_code: int | None = None
    output_duty_cycle: float | None = None


class IconController:
    def __init__(self, manager: GridManager, peer_id: bytes) -> None:
        self.manager = manager
        self.peer_id = peer_id
        self.rooms: dict[int, IconRoom] = {}
        self.available = False
        self.mode: str | None = None
        self.hardware: str | None = None
        self._firmware_version: str | None = None
        self._firmware_build: int | None = None
        self.ready = asyncio.Event()
        self._listeners: list[Callable[[], None]] = []
        self._peer: PeerConnection | None = None
        self._task: asyncio.Task[None] | None = None
        self._send_lock = asyncio.Lock()
        self._command_lock = asyncio.Lock()
        self._setpoint_waiters: dict[tuple[int, str], set[asyncio.Event]] = {}

    @property
    def firmware(self) -> str | None:
        if self._firmware_version is not None and self._firmware_build is not None:
            return f"{self._firmware_version}.{self._firmware_build}"
        return self._firmware_version

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def _notify(self) -> None:
        for listener in tuple(self._listeners):
            listener()

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _run(self) -> None:
        while True:
            peer = None
            try:
                peer = PeerConnection(await self.manager.grid())
                await peer.connect(self.peer_id, dominion.PROTOCOL_NAME)
                self._peer = peer
                self.rooms = {number: IconRoom(number, room.name) for number, room in self.rooms.items()}
                self.available = True
                self._notify()
                for code in (Msg.GLOBAL_HARDWAREREVISION, Msg.GLOBAL_SOFTWAREREVISION, Msg.GLOBAL_SOFTWAREBUILDREVISION):
                    await self._send(MsgClass.DEVICEGLOBAL, code)
                for msg_class in range(FIRST_ROOM, LAST_ROOM + 1):
                    await self._send(msg_class, ROOM_NAME)
                while True:
                    try:
                        payload = await peer.recv(timeout=15)
                    except TimeoutError:
                        # Same lightweight liveness request as the Java client.
                        await self._send(ALL_ROOMS, VACATION_SETPOINT)
                        payload = await peer.recv(timeout=15)
                    for packet in dominion.parse_stream(payload):
                        await self._handle_packet(packet)
            except (DeviSmartError, OSError, TimeoutError) as exc:
                _LOGGER.debug("Icon session ended: %s", type(exc).__name__)
            finally:
                self._peer = None
                self.available = False
                self.ready.clear()
                for waiters in self._setpoint_waiters.values():
                    for waiter in waiters:
                        waiter.set()
                self._notify()
                if peer is not None:
                    await peer.close()
            await asyncio.sleep(10)

    async def _send(self, msg_class: int, code: int, payload: bytes = b"") -> None:
        peer = self._peer
        if peer is None:
            raise GridError("Icon controller is not connected")
        async with self._send_lock:
            if self._peer is not peer:
                raise GridError("Icon connection changed")
            await peer.send(bytes([not payload]) + dominion.HEADER.pack(msg_class, code, len(payload)) + payload)
            await asyncio.sleep(0.1)

    async def _handle_packet(self, packet: dominion.Packet) -> None:
        if packet.msg_class == MsgClass.DEVICEGLOBAL:
            self._handle_device_info(packet)
            return
        if not FIRST_ROOM <= packet.msg_class <= LAST_ROOM:
            return
        number = packet.msg_class - FIRST_ROOM
        code = packet.msg_code
        room = self.rooms.get(number)
        if code == ROOM_NAME:
            name = packet.string()
            if not name:
                return
            self.rooms[number] = replace(room, name=name) if room else IconRoom(number, name)
            for requested in (
                ROOM_TEMPERATURE, ROOM_PRESET, HEATING_STATE, ACTIVE_TARGET, *SETPOINTS.values(),
                ROOM_ERROR_CODE, OUTPUT_DUTY_CYCLE_SLOW,
            ):
                await self._send(packet.msg_class, requested)
            self._notify()
            return
        if room is None:
            return
        if code == ROOM_TEMPERATURE:
            room = replace(room, current_temperature=packet.decimal())
        elif code == ROOM_PRESET:
            index = packet.u8()
            preset = PRESETS[index] if index < len(PRESETS) else None
            target = room.setpoints.get(preset) if preset is not None else None
            room = replace(room, preset=preset, target_temperature=target)
            if preset is not None and preset not in room.setpoints:
                await self._send(packet.msg_class, SETPOINTS[preset])
        elif code == HEATING_STATE:
            state = packet.u8()
            mode = {1: "heat", 2: "cool"}.get(state)
            if mode is not None:
                self.mode = mode
            room = replace(room, mode=mode or room.mode, action={0: "idle", 1: "heating", 2: "cooling"}.get(state))
        elif code == ACTIVE_TARGET:
            if len(packet.payload) < 2:
                return
            room = replace(room, reported_target=packet.decimal())
        elif code == ROOM_ERROR_CODE:
            room = replace(room, error_code=packet.u16())
        elif code == OUTPUT_DUTY_CYCLE_SLOW:
            room = replace(room, output_duty_cycle=round(packet.u8() * 100 / 255, 1))
        elif code in PRESET_BY_SETPOINT:
            preset = PRESET_BY_SETPOINT[code]
            value = packet.decimal()
            for waiter in self._setpoint_waiters.get((number, preset), ()):
                waiter.set()
            room = replace(
                room,
                setpoints={**room.setpoints, preset: value},
                target_temperature=value if room.preset == preset else room.target_temperature,
            )
        else:
            return
        previous = self.rooms[number]
        if room == previous:
            return
        self.rooms[number] = room
        if room.current_temperature is not None and room.target_temperature is not None:
            self.ready.set()
        self._notify()
        if previous.target_temperature is not None and (
            room.preset != previous.preset or room.target_temperature != previous.target_temperature
        ):
            await self._send(packet.msg_class, ACTIVE_TARGET)

    def _handle_device_info(self, packet: dominion.Packet) -> None:
        if len(packet.payload) < 2:
            return
        match packet.msg_code:
            case Msg.GLOBAL_HARDWAREREVISION:
                self.hardware = packet.version()
            case Msg.GLOBAL_SOFTWAREREVISION:
                self._firmware_version = packet.version()
            case Msg.GLOBAL_SOFTWAREBUILDREVISION:
                self._firmware_build = packet.u16()
            case _:
                return
        self._notify()

    async def set_temperature(self, number: int, temperature: float, *, preset: str | None = None) -> None:
        if not isfinite(temperature) or not MIN_TEMPERATURE <= temperature <= MAX_TEMPERATURE:
            raise ValueError(f"Temperature must be between {MIN_TEMPERATURE:g} and {MAX_TEMPERATURE:g} °C")
        async with self._command_lock:
            if preset is None:
                preset = self.rooms[number].preset
            if preset is None:
                raise ProtocolError("The room has not reported its active preset")
            code = SETPOINTS[preset]
            await self._send(FIRST_ROOM + number, code, pack("<h", round(temperature * 100)))
            await self._send(FIRST_ROOM + number, code)

    async def set_temperature_confirmed(self, number: int, temperature: float, *, preset: str) -> None:
        """Write a preset and confirm it from that preset's readback, with one retry of the read."""
        peer = self._peer
        key = (number, preset)
        updated = asyncio.Event()
        waiters = self._setpoint_waiters.setdefault(key, set())
        waiters.add(updated)

        async def next_report() -> float | None:
            await updated.wait()
            updated.clear()
            if self._peer is not peer:
                raise GridError("Icon connection changed before the setpoint was confirmed")
            return self.rooms[number].setpoints.get(preset)

        try:
            await self.set_temperature(number, temperature, preset=preset)
            expected = round(temperature * 100) / 100
            try:
                async with asyncio.timeout(SETPOINT_CONFIRM_TIMEOUT):
                    while True:
                        if await next_report() == expected:
                            return
            except TimeoutError:
                updated.clear()
            if self._peer is not peer:
                raise GridError("Icon connection changed before the setpoint was confirmed")
            await self._send(FIRST_ROOM + number, SETPOINTS[preset])
            try:
                actual = await asyncio.wait_for(next_report(), SETPOINT_CONFIRM_TIMEOUT)
            except TimeoutError as exc:
                raise ProtocolError("Icon did not report the setpoint after the write") from exc
            if actual != expected:
                raise ProtocolError("Icon did not confirm the requested setpoint")
        finally:
            waiters.remove(updated)
            if not waiters:
                del self._setpoint_waiters[key]

    async def set_preset(self, number: int, preset: str) -> None:
        async with self._command_lock:
            await self._send(FIRST_ROOM + number, ROOM_PRESET, bytes([PRESETS.index(preset)]))
            await self._send(FIRST_ROOM + number, ROOM_PRESET)
