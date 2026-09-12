"""High-level DEVIreg Smart thermostat client with self-healing connection.

Reliability design:
  * one asyncio task owns the connection lifecycle (connect -> read loop -> backoff -> retry)
  * watchdog: request a value after `idle_ping` s of silence, declare dead after `idle_timeout` s
  * every write is followed by a read-back request; the device echo updates state
  * parse errors are logged per packet and never tear the session down
  * state snapshot is an immutable dataclass; listeners are called on change
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from . import dominion as dom
from .dominion import Alarm, ControlModeCmd, ControlState, Msg, RegulationType
from .errors import ConnectionClosed, DeviSmartError, NotConnected, ProtocolError
from .schedule import PART1_LEN, PART2_LEN, WeekSchedule
from .sdg.grid import GridConnection
from .sdg.peer import PeerConnection

_LOGGER = logging.getLogger(__name__)

# User-facing control modes (same vocabulary as the DEVI app)
MODE_SCHEDULE = "schedule"
MODE_MANUAL = "manual"
MODE_OVERRIDE = "override"  # temporary "at home" until end of period
MODE_VACATION = "vacation"
MODE_PAUSE = "pause"  # frost protection
MODE_OFF = "off"
MODES = (MODE_SCHEDULE, MODE_MANUAL, MODE_OVERRIDE, MODE_VACATION, MODE_PAUSE, MODE_OFF)

_STATE_TO_MODE = {
    ControlState.MANUAL: MODE_MANUAL,
    ControlState.AT_HOME: MODE_SCHEDULE,
    ControlState.AWAY: MODE_SCHEDULE,
    ControlState.VACATION: MODE_VACATION,
    ControlState.PAUSE: MODE_PAUSE,
    ControlState.OFF: MODE_OFF,
    ControlState.AT_HOME_OVERRIDE: MODE_OVERRIDE,
}

# Which setpoint the thermostat regulates towards in each control state
_STATE_TO_SETPOINT = {
    ControlState.MANUAL: Msg.SCHEDULER_SETPOINT_MANUAL,
    ControlState.AT_HOME: Msg.SCHEDULER_SETPOINT_COMFORT,
    ControlState.AWAY: Msg.SCHEDULER_SETPOINT_ECONOMY,
    ControlState.VACATION: Msg.SCHEDULER_SETPOINT_AWAY,
    ControlState.PAUSE: Msg.SCHEDULER_SETPOINT_FROST_PROTECTION,
    ControlState.AT_HOME_OVERRIDE: Msg.SCHEDULER_SETPOINT_TEMPORARY,
}

_SETPOINT_ATTR = {
    Msg.SCHEDULER_SETPOINT_MANUAL: "setpoint_manual",
    Msg.SCHEDULER_SETPOINT_COMFORT: "setpoint_comfort",
    Msg.SCHEDULER_SETPOINT_ECONOMY: "setpoint_economy",
    Msg.SCHEDULER_SETPOINT_AWAY: "setpoint_away",
    Msg.SCHEDULER_SETPOINT_FROST_PROTECTION: "setpoint_frost_protection",
    Msg.SCHEDULER_SETPOINT_TEMPORARY: "setpoint_temporary",
    Msg.SCHEDULER_SETPOINT_FLOOR_COMFORT: "setpoint_min_floor",
    Msg.SCHEDULER_SETPOINT_MAX_FLOOR: "setpoint_max_floor",
    Msg.HEATING_LOW_TEMPERATURE_WARNING: "setpoint_low_temp_warning",
}

MIN_TEMP = 5.0
MAX_TEMP = 35.0


@dataclass(frozen=True)
class DeviceState:
    connected: bool = False
    last_update: float | None = None  # time.monotonic()
    # identity
    serial_number: int | None = None
    product_id: int | None = None
    firmware: str | None = None
    hardware: str | None = None
    production_date: datetime | None = None
    room_name: str | None = None
    house_name: str | None = None
    zone_name: str | None = None
    wifi_ssid: str | None = None
    wifi_strength_dbm: int | None = None
    cloud_connected: bool | None = None
    connection_count: int | None = None
    # configuration
    regulation_type: int | None = None
    sensor_type: int | None = None
    floor_type: int | None = None
    room_type: int | None = None
    output_power_w: int | None = None  # None when external relay / unknown
    # live
    temperature_floor: float | None = None
    temperature_room: float | None = None
    heating: bool | None = None
    control_state: int | None = None
    alarms: int = 0
    floor_sensor_connected: bool | None = None
    window_open: bool | None = None
    breakout: bool | None = None
    # settings
    setpoint_manual: float | None = None
    setpoint_comfort: float | None = None
    setpoint_economy: float | None = None
    setpoint_away: float | None = None
    setpoint_frost_protection: float | None = None
    setpoint_temporary: float | None = None
    setpoint_min_floor: float | None = None
    setpoint_max_floor: float | None = None
    setpoint_low_temp_warning: float | None = None
    min_floor_enabled: bool | None = None
    window_detection: bool | None = None
    forecast: bool | None = None
    screen_lock: bool | None = None
    brightness: int | None = None
    vacation_planned: bool | None = None
    # counters (seconds)
    relay_on_time_total_s: int | None = None
    relay_on_time_30d_s: int | None = None
    relay_on_time_7d_s: int | None = None
    relay_switch_count: int | None = None
    system_runtime_s: int | None = None
    device_time: datetime | None = None
    schedule: WeekSchedule | None = None

    # ------------------------------------------------------------ derived
    @property
    def mode(self) -> str | None:
        if self.control_state is None:
            return None
        return (
            _STATE_TO_MODE.get(ControlState(self.control_state))
            if self.control_state in ControlState._value2member_map_
            else None
        )

    @property
    def control_state_name(self) -> str | None:
        if self.control_state is None:
            return None
        try:
            return ControlState(self.control_state).name.lower()
        except ValueError:
            return f"unknown_{self.control_state}"

    @property
    def active_setpoint_attr(self) -> str | None:
        if self.control_state is None:
            return None
        code = _STATE_TO_SETPOINT.get(self.control_state)
        return _SETPOINT_ATTR[code] if code else None

    @property
    def target_temperature(self) -> float | None:
        attr = self.active_setpoint_attr
        return getattr(self, attr) if attr else None

    @property
    def current_temperature(self) -> float | None:
        """Temperature the thermostat regulates on (room unless floor-only regulation)."""
        if self.regulation_type == RegulationType.FLOOR:
            return self.temperature_floor
        if self.temperature_room is not None:
            return self.temperature_room
        return self.temperature_floor

    def energy_kwh(self, seconds: int | None) -> float | None:
        if seconds is None or not self.output_power_w:
            return None
        return round(seconds / 3600 * self.output_power_w / 1000, 3)

    def alarm_active(self, alarm: Alarm) -> bool:
        return bool(self.alarms & alarm)


Listener = Callable[["DeviSmartDevice"], None]


class DeviSmartDevice:
    """One thermostat. Call `start()`; it keeps itself connected until `stop()`."""

    def __init__(
        self,
        grid_provider: Callable[[], asyncio.Future[GridConnection] | Any],
        peer_id: bytes,
        *,
        name: str = "",
        idle_ping: float = 15.0,
        idle_timeout: float = 45.0,
        backoff_min: float = 5.0,
        backoff_max: float = 300.0,
        command_timeout: float = 10.0,
    ) -> None:
        self._grid_provider = grid_provider
        self.peer_id = peer_id
        self.name = name or peer_id.hex()[:8]
        self.idle_ping = idle_ping
        self.idle_timeout = idle_timeout
        self.backoff_min = backoff_min
        self.backoff_max = backoff_max
        self.command_timeout = command_timeout

        self.state = DeviceState()
        self.last_error: str | None = None
        self._listeners: list[Listener] = []
        self._conn: PeerConnection | None = None
        self._task: asyncio.Task | None = None
        self._last_rx = 0.0
        self._first_state = asyncio.Event()
        self._pending_reads: set[int] = set()
        self._stopping = False
        self._sched_part1: bytes | None = None
        self._sched_part2: bytes | None = None

    # ------------------------------------------------------------ lifecycle
    def add_listener(self, cb: Listener) -> Callable[[], None]:
        self._listeners.append(cb)

        def remove() -> None:
            if cb in self._listeners:
                self._listeners.remove(cb)

        return remove

    def _notify(self) -> None:
        for cb in list(self._listeners):
            try:
                cb(self)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Listener failed")

    def _set(self, **changes: Any) -> None:
        new = replace(self.state, **changes)
        if new != self.state:
            self.state = new
            self._notify()

    async def start(self) -> None:
        if self._task is None:
            self._stopping = False
            self._task = asyncio.get_running_loop().create_task(self._run(), name=f"devismart-{self.name}")

    async def stop(self) -> None:
        self._stopping = True
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await self._disconnect()
        self._set(connected=False)

    async def wait_for_state(self, timeout: float) -> bool:
        try:
            await asyncio.wait_for(self._first_state.wait(), timeout)
            return True
        except TimeoutError:
            return False

    @property
    def connected(self) -> bool:
        return self._conn is not None and self._conn.connected

    async def _disconnect(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            await conn.close()

    # ---------------------------------------------------------- main loop
    async def _run(self) -> None:
        backoff = self.backoff_min
        while not self._stopping:
            try:
                await self._session()
                backoff = self.backoff_min  # session ended cleanly -> reset
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{type(exc).__name__}: {exc}"
                _LOGGER.warning(
                    "[%s] connection lost: %s (retry in %.0fs)",
                    self.name,
                    self.last_error,
                    backoff,
                )
            await self._disconnect()
            self._set(connected=False)
            if self._stopping:
                return
            await asyncio.sleep(backoff * random.uniform(0.8, 1.2))
            backoff = min(backoff * 2, self.backoff_max)

    async def _session(self) -> None:
        grid = await self._grid_provider()
        conn = PeerConnection(grid)
        _LOGGER.info("[%s] connecting to %s", self.name, self.peer_id.hex())
        await conn.connect(self.peer_id, dom.PROTOCOL_NAME)
        self._conn = conn
        self._last_rx = time.monotonic()
        self.last_error = None
        _LOGGER.info("[%s] connected", self.name)
        self._set(connected=True)
        # The device dumps its full state right after connecting; also ask for the
        # counters that are not part of the dump.
        await self._send(
            dom.request(Msg.LOG_ENERGY_CONSUMPTION_7DAYS)
            + dom.request(Msg.LOG_ENERGY_CONSUMPTION_30DAYS)
            + dom.request(Msg.SYSTEM_RUNTIME_INFO_RELAY_ON_TIME)
        )
        reader = asyncio.get_running_loop().create_task(self._read_loop(conn))
        try:
            while True:
                await asyncio.sleep(5)
                if reader.done():
                    exc = reader.exception()
                    raise exc if exc else ConnectionClosed("reader finished")
                idle = time.monotonic() - self._last_rx
                if idle > self.idle_timeout:
                    raise ConnectionClosed(f"no data for {idle:.0f}s")
                if idle > self.idle_ping:
                    _LOGGER.debug("[%s] idle %.0fs, pinging", self.name, idle)
                    await self._send(dom.request(Msg.HEATING_TEMPERATURE_FLOOR))
                if grid.closed.done():
                    raise ConnectionClosed("grid connection closed")
        finally:
            reader.cancel()
            try:
                await reader
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    async def _read_loop(self, conn: PeerConnection) -> None:
        while True:
            data = await conn.recv(timeout=None)
            self._last_rx = time.monotonic()
            self._handle_message(data)

    # ---------------------------------------------------------- inbound
    def _handle_message(self, data: bytes) -> None:
        try:
            packets = dom.parse_stream(data)
        except ProtocolError as exc:
            _LOGGER.warning("[%s] malformed message (%s): %s", self.name, exc, data.hex())
            return
        changes: dict[str, Any] = {}
        for pkt in packets:
            try:
                self._handle_packet(pkt, changes)
            except (ProtocolError, ValueError, IndexError) as exc:
                _LOGGER.debug("[%s] skipping packet %s: %s", self.name, pkt, exc)
        if changes:
            changes["last_update"] = time.monotonic()
            self._set(**changes)
            if self.state.control_state is not None and self.state.temperature_floor is not None:
                self._first_state.set()

    def _handle_packet(self, p: dom.Packet, ch: dict[str, Any]) -> None:  # noqa: C901 - flat dispatch table
        code = p.msg_code
        self._pending_reads.discard(code)
        if code == Msg.HEATING_TEMPERATURE_FLOOR:
            ch["temperature_floor"] = p.decimal()
        elif code == Msg.HEATING_TEMPERATURE_ROOM:
            ch["temperature_room"] = p.decimal()
        elif code in _SETPOINT_ATTR:
            ch[_SETPOINT_ATTR[Msg(code)]] = p.decimal()
        elif code == Msg.SCHEDULER_CONTROL_INFO:
            ch["control_state"] = p.u8()
        elif code == Msg.SYSTEM_HEATING_INFO:
            ch["heating"] = p.bool()
        elif code == Msg.SYSTEM_ALARM_INFO:
            ch["alarms"] = p.u8()
        elif code == Msg.SCHEDULER_SETPOINT_FLOOR_COMFORT_ENABLED:
            ch["min_floor_enabled"] = p.bool()
        elif code == Msg.SYSTEM_WINDOW_OPEN:
            ch["window_detection"] = p.bool()
        elif code == Msg.SYSTEM_INFO_WINDOW_OPEN_DETECTION:
            ch["window_open"] = p.bool()
        elif code == Msg.SYSTEM_INFO_FORECAST_ENABLED:
            ch["forecast"] = p.bool()
        elif code == Msg.SYSTEM_UI_SAFETY_LOCK:
            ch["screen_lock"] = p.bool()
        elif code == Msg.SYSTEM_UI_BRIGTHNESS:
            ch["brightness"] = p.u8()
        elif code == Msg.SYSTEM_INFO_BREAKOUT:
            ch["breakout"] = p.bool()
        elif code == Msg.SYSTEM_INFO_FLOOR_SENSOR_CONNECTED:
            ch["floor_sensor_connected"] = p.bool()
        elif code == Msg.SCHEDULER_AWAY_ISPLANNED:
            ch["vacation_planned"] = p.bool()
        elif code == Msg.MDG_CONNECTED_TO_SERVER:
            ch["cloud_connected"] = p.bool()
        elif code == Msg.MDG_CONNECTION_COUNT:
            ch["connection_count"] = p.u8()
        elif code == Msg.WIFI_CONNECTED_STRENGTH:
            ch["wifi_strength_dbm"] = p.i16()
        elif code in (Msg.WIFI_CONNECT_SSID, Msg.WIFI_CONNECTED_SSID):
            ch["wifi_ssid"] = p.string()
        elif code == Msg.SYSTEM_ROOM_NAME:
            ch["room_name"] = p.string()
        elif code == Msg.SYSTEM_HOUSE_NAME:
            ch["house_name"] = p.string()
        elif code == Msg.SYSTEM_ZONE_NAME:
            ch["zone_name"] = p.string()
        elif code == Msg.GLOBAL_SERIALNUMBER:
            ch["serial_number"] = p.u32()
        elif code == Msg.GLOBAL_PRODUCTID:
            ch["product_id"] = p.u16()
        elif code == Msg.GLOBAL_HARDWAREREVISION:
            ch["hardware"] = p.version()
        elif code == Msg.GLOBAL_SOFTWAREREVISION:
            self._fw_ver = p.version()
            ch["firmware"] = self._fw_string()
        elif code == Msg.GLOBAL_SOFTWAREBUILDREVISION:
            self._fw_build = p.u16()
            ch["firmware"] = self._fw_string()
        elif code == Msg.GLOBAL_PRODUCTIONDATE:
            ch["production_date"] = p.date()
        elif code == Msg.SYSTEM_TIME:
            ch["device_time"] = p.date()
        elif code == Msg.SYSTEM_RUNTIME_INFO_RELAY_ON_TIME or code == Msg.LOG_ENERGY_CONSUMPTION_TOTAL:
            ch["relay_on_time_total_s"] = p.u32()
        elif code == Msg.LOG_ENERGY_CONSUMPTION_30DAYS:
            ch["relay_on_time_30d_s"] = p.u32()
        elif code == Msg.LOG_ENERGY_CONSUMPTION_7DAYS:
            ch["relay_on_time_7d_s"] = p.u32()
        elif code == Msg.SYSTEM_RUNTIME_INFO_RELAY_COUNT:
            ch["relay_switch_count"] = p.u32()
        elif code == Msg.SYSTEM_RUNTIME_INFO_SYSTEM_RUNTIME:
            ch["system_runtime_s"] = p.u32()
        elif code in (Msg.SCHEDULER_WEEK, Msg.SCHEDULER_WEEK_2):
            data = p.array()
            if code == Msg.SCHEDULER_WEEK and len(data) == PART1_LEN:
                self._sched_part1 = data
            elif code == Msg.SCHEDULER_WEEK_2 and len(data) == PART2_LEN:
                self._sched_part2 = data
            else:
                raise ProtocolError(f"unexpected schedule part length {len(data)}")
            if self._sched_part1 is not None and self._sched_part2 is not None:
                ch["schedule"] = WeekSchedule.from_parts(self._sched_part1, self._sched_part2)
        elif code == Msg.SYSTEM_WIZARD_INFO:
            wi = p.wizard_info()
            ch["regulation_type"] = wi.regulation_type
            ch["sensor_type"] = wi.sensor_type
            ch["floor_type"] = wi.flooring_type
            ch["room_type"] = wi.room_type
            ch["output_power_w"] = None if wi.output_power_w == dom.EXTERNAL_RELAY_POWER else wi.output_power_w

    _fw_ver: str | None = None
    _fw_build: int | None = None

    def _fw_string(self) -> str | None:
        if self._fw_ver is None:
            return None
        return f"{self._fw_ver}.{self._fw_build}" if self._fw_build is not None else self._fw_ver

    # ---------------------------------------------------------- outbound
    async def _send(self, data: bytes) -> None:
        conn = self._conn
        if conn is None or not conn.connected:
            raise NotConnected(f"{self.name} is not connected")
        try:
            await asyncio.wait_for(conn.send(data), self.command_timeout)
        except TimeoutError as exc:
            raise ConnectionClosed("send timed out") from exc

    async def _write_and_confirm(self, data: bytes, codes: list[int]) -> None:
        """Send a write, then request the values back so state reflects the device."""
        await self._send(data + b"".join(dom.request(c) for c in codes))

    async def refresh(self) -> None:
        """Ask for the volatile values (temperatures, state, counters)."""
        await self._send(
            b"".join(
                dom.request(c)
                for c in (
                    Msg.HEATING_TEMPERATURE_FLOOR,
                    Msg.HEATING_TEMPERATURE_ROOM,
                    Msg.SCHEDULER_CONTROL_INFO,
                    Msg.SYSTEM_HEATING_INFO,
                    Msg.SYSTEM_ALARM_INFO,
                    Msg.LOG_ENERGY_CONSUMPTION_7DAYS,
                    Msg.LOG_ENERGY_CONSUMPTION_30DAYS,
                    Msg.SYSTEM_RUNTIME_INFO_RELAY_ON_TIME,
                    Msg.WIFI_CONNECTED_STRENGTH,
                )
            )
        )

    @staticmethod
    def _check_temp(value: float, lo: float = MIN_TEMP, hi: float = MAX_TEMP) -> float:
        if not (lo <= value <= hi):
            raise ValueError(f"temperature {value} out of range {lo}-{hi}")
        return round(value * 2) / 2  # device resolution is 0.5 C

    async def set_setpoint(self, attr: str, value: float) -> None:
        code = next((c for c, a in _SETPOINT_ATTR.items() if a == attr), None)
        if code is None:
            raise ValueError(f"unknown setpoint {attr}")
        value = self._check_temp(value)
        await self._write_and_confirm(dom.write_decimal(code, value), [code])

    async def set_target_temperature(self, value: float) -> None:
        """Set the setpoint that is active in the current mode."""
        attr = self.state.active_setpoint_attr
        if attr is None:
            raise DeviSmartError(f"no adjustable setpoint in mode {self.state.mode!r}")
        await self.set_setpoint(attr, value)

    async def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f"unknown mode {mode}")
        cur = self.state.control_state
        if cur in (ControlState.CONFIGURING, ControlState.FATAL):
            raise DeviSmartError(f"thermostat is in {ControlState(cur).name} state")
        if self.state.mode == mode:
            return
        buf = bytearray()
        # Special modes must be cancelled explicitly before another one is selected
        if cur == ControlState.VACATION:
            buf += dom.write_away_interval(None, None)
            buf += dom.write_bool(Msg.SCHEDULER_AWAY_ISPLANNED, False)
        elif cur == ControlState.PAUSE:
            buf += dom.write_u8(Msg.SCHEDULER_CONTROL_MODE, ControlModeCmd.FROST_PROTECTION_OFF)
        elif cur == ControlState.OFF:
            buf += dom.write_u8(Msg.SCHEDULER_CONTROL_MODE, ControlModeCmd.OFF_STATE_OFF)
        elif cur == ControlState.AT_HOME_OVERRIDE:
            buf += dom.write_u8(Msg.SCHEDULER_CONTROL_MODE, ControlModeCmd.TEMPORARY_HOME_OFF)

        if mode == MODE_MANUAL:
            buf += dom.write_u8(Msg.SCHEDULER_CONTROL_MODE, ControlModeCmd.WEEKLY_SCHEDULE_OFF)
        elif mode == MODE_SCHEDULE:
            buf += dom.write_u8(Msg.SCHEDULER_CONTROL_MODE, ControlModeCmd.WEEKLY_SCHEDULE_ON)
        elif mode == MODE_OVERRIDE:
            buf += dom.write_u8(Msg.SCHEDULER_CONTROL_MODE, ControlModeCmd.TEMPORARY_HOME_ON)
        elif mode == MODE_VACATION:
            buf += dom.write_away_interval(None, None)
            buf += dom.write_bool(Msg.SCHEDULER_AWAY_ISPLANNED, True)
        elif mode == MODE_PAUSE:
            buf += dom.write_u8(Msg.SCHEDULER_CONTROL_MODE, ControlModeCmd.FROST_PROTECTION_ON)
        elif mode == MODE_OFF:
            buf += dom.write_u8(Msg.SCHEDULER_CONTROL_MODE, ControlModeCmd.OFF_STATE_ON)
        await self._write_and_confirm(bytes(buf), [Msg.SCHEDULER_CONTROL_INFO])

    async def set_manual(self, temperature: float) -> None:
        """Switch to manual mode and set its setpoint in one go."""
        temperature = self._check_temp(temperature)
        if self.state.mode != MODE_MANUAL:
            await self.set_mode(MODE_MANUAL)
        await self.set_setpoint("setpoint_manual", temperature)

    async def set_switch(self, name: str, on: bool) -> None:
        codes = {
            "min_floor_enabled": Msg.SCHEDULER_SETPOINT_FLOOR_COMFORT_ENABLED,
            "window_detection": Msg.SYSTEM_WINDOW_OPEN,
            "forecast": Msg.SYSTEM_INFO_FORECAST_ENABLED,
            "screen_lock": Msg.SYSTEM_UI_SAFETY_LOCK,
        }
        code = codes.get(name)
        if code is None:
            raise ValueError(f"unknown switch {name}")
        await self._write_and_confirm(dom.write_bool(code, on), [code])

    async def set_schedule(self, schedule: WeekSchedule) -> None:
        """Replace the weekly "at home" schedule (both halves), then read it back."""
        part1, part2 = schedule.to_parts()
        self._sched_part1 = self._sched_part2 = None
        await self._write_and_confirm(
            dom.write_array(Msg.SCHEDULER_WEEK, part1) + dom.write_array(Msg.SCHEDULER_WEEK_2, part2),
            [Msg.SCHEDULER_WEEK, Msg.SCHEDULER_WEEK_2],
        )

    async def set_brightness(self, value: int) -> None:
        if not 10 <= value <= 100:
            raise ValueError("brightness must be 10-100")
        await self._write_and_confirm(dom.write_u8(Msg.SYSTEM_UI_BRIGTHNESS, value), [Msg.SYSTEM_UI_BRIGTHNESS])
