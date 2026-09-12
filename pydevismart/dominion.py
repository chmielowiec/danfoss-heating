"""Dominion application protocol used by DEVIreg Smart thermostats.

Packet header (little-endian): u8 msg_class, u16 msg_code, u8 payload_len.
Outgoing packets are prefixed with one byte: 0 = write, 1 = read request.
Multiple packets may be concatenated in a single tunnel message.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import IntEnum, IntFlag

from .errors import ProtocolError

PROTOCOL_NAME = "dominion-1.0"
CONFIG_PROTOCOL_NAME = "dominion-configuration-1.0"
HEADER = struct.Struct("<BHB")
HEADER_SIZE = HEADER.size  # 4
DECIMAL_NAN = 0x8000  # reported by missing sensors


class MsgClass(IntEnum):
    DEVICEGLOBAL = 0
    TESTANDPRODUCTION = 1
    WIFI = 2
    MDG = 3
    SOFTWAREUPDATE = 4
    DOMINION_SYSTEM = 5
    DOMINION_HEATING = 6
    DOMINION_SCHEDULER = 7
    DOMINION_LOGS = 8


class Msg(IntEnum):
    # DEVICEGLOBAL
    GLOBAL_SOFTWAREBUILDREVISION = 8
    GLOBAL_PRODUCTID = 19
    GLOBAL_SERIALNUMBER = 22
    GLOBAL_HARDWAREREVISION = 34
    GLOBAL_SOFTWAREREVISION = 35
    GLOBAL_PRODUCTIONDATE = 44
    # WIFI
    WIFI_CONNECTED_SSID = 29768
    WIFI_CONNECT_SSID = 29769
    WIFI_CONNECTED_STRENGTH = 29804
    # MDG
    MDG_CONNECTED_TO_SERVER = 29825
    MDG_CONNECTION_COUNT = 30470
    # DOMINION_SYSTEM
    SYSTEM_RUNTIME_INFO_RELAY_COUNT = 29232
    SYSTEM_RUNTIME_INFO_RELAY_ON_TIME = 29233
    SYSTEM_RUNTIME_INFO_SYSTEM_RUNTIME = 29234
    SYSTEM_TIME = 29237
    SYSTEM_WIZARD_INFO = 29239
    SYSTEM_HEATING_INFO = 29240
    SYSTEM_ALARM_INFO = 29241
    SYSTEM_WINDOW_OPEN = 29242
    SYSTEM_INFO_FLOOR_SENSOR_CONNECTED = 29243
    SYSTEM_INFO_FORECAST_ENABLED = 29244
    SYSTEM_INFO_BREAKOUT = 29245
    SYSTEM_INFO_WINDOW_OPEN_DETECTION = 29246
    SYSTEM_UI_BRIGTHNESS = 29247
    SYSTEM_ROOM_NAME = 29250
    SYSTEM_HOUSE_NAME = 29251
    SYSTEM_ZONE_NAME = 29252
    SYSTEM_UI_SAFETY_LOCK = 29268
    # DOMINION_HEATING
    HEATING_TEMPERATURE_FLOOR = 29298
    HEATING_TEMPERATURE_ROOM = 29299
    HEATING_LOW_TEMPERATURE_WARNING = 29300
    # DOMINION_SCHEDULER
    SCHEDULER_CONTROL_INFO = 29328
    SCHEDULER_CONTROL_MODE = 29329
    SCHEDULER_SETPOINT_COMFORT = 29330
    SCHEDULER_SETPOINT_ECONOMY = 29331
    SCHEDULER_SETPOINT_MANUAL = 29332
    SCHEDULER_SETPOINT_AWAY = 29333
    SCHEDULER_SETPOINT_FROST_PROTECTION = 29334
    SCHEDULER_SETPOINT_FLOOR_COMFORT = 29335
    SCHEDULER_SETPOINT_FLOOR_COMFORT_ENABLED = 29336
    SCHEDULER_SETPOINT_MAX_FLOOR = 29337
    SCHEDULER_SETPOINT_TEMPORARY = 29338
    SCHEDULER_AWAY_ISPLANNED = 29339
    SCHEDULER_AWAY = 29340
    SCHEDULER_WEEK = 29341
    SCHEDULER_WEEK_2 = 29342
    # DOMINION_LOGS
    LOG_ENERGY_CONSUMPTION_TOTAL = 29377
    LOG_ENERGY_CONSUMPTION_30DAYS = 29378
    LOG_ENERGY_CONSUMPTION_7DAYS = 29379


MSG_CLASS_OF: dict[int, MsgClass] = {
    **{m: MsgClass.DEVICEGLOBAL for m in (8, 19, 22, 34, 35, 44)},
    **{m: MsgClass.WIFI for m in (29768, 29769, 29804)},
    **{m: MsgClass.MDG for m in (29825, 30470)},
    **{m: MsgClass.DOMINION_SYSTEM for m in range(29232, 29276)},
    **{m: MsgClass.DOMINION_HEATING for m in range(29296, 29302)},
    **{m: MsgClass.DOMINION_SCHEDULER for m in range(29328, 29343)},
    **{m: MsgClass.DOMINION_LOGS for m in range(29376, 29381)},
}


class ControlState(IntEnum):
    CONFIGURING = 0
    MANUAL = 1
    AT_HOME = 2
    AWAY = 3
    VACATION = 4
    FATAL = 5
    PAUSE = 6
    OFF = 7
    AT_HOME_OVERRIDE = 8


class ControlModeCmd(IntEnum):
    WEEKLY_SCHEDULE_ON = 0
    WEEKLY_SCHEDULE_OFF = 1
    OFF_STATE_ON = 2
    OFF_STATE_OFF = 3
    FROST_PROTECTION_ON = 4
    FROST_PROTECTION_OFF = 5
    TEMPORARY_HOME_ON = 6
    TEMPORARY_HOME_OFF = 7


class Alarm(IntFlag):
    DISCONNECTED = 1
    SHORT_CIRCUITED = 2
    OVERHEAT = 4
    UNRECOVERABLE = 8


class RegulationType(IntEnum):
    ROOM = 0
    FLOOR = 1
    ROOM_AND_FLOOR = 2


SENSOR_TYPES = (
    "Aube 10K",
    "Devi 15K",
    "Eberle 33K",
    "Ensto 47K",
    "Fenix 10K",
    "OJ 12K",
    "Raychem 10K",
    "Teplolux 6.8K",
    "WarmUp 12K",
)
FLOOR_TYPES = ("Tiles", "Hardwood", "Laminate", "Carpet")
ROOM_TYPES = ("Bathroom", "Kitchen", "Living room", "Bedroom")
POWER_SCALE = 25
EXTERNAL_RELAY_POWER = 255 * POWER_SCALE


@dataclass(frozen=True)
class WizardInfo:
    sensor_type: int
    regulation_type: int
    flooring_type: int
    room_type: int
    output_power_w: int  # EXTERNAL_RELAY_POWER means external relay / unknown


@dataclass(frozen=True)
class Packet:
    msg_class: int
    msg_code: int
    payload: bytes

    # ------------------------------------------------------------ decoding
    def u8(self) -> int:
        self._need(1)
        return self.payload[0]

    def bool(self) -> bool:
        return self.u8() != 0

    def i16(self) -> int:
        self._need(2)
        return struct.unpack_from("<h", self.payload)[0]

    def u16(self) -> int:
        self._need(2)
        return struct.unpack_from("<H", self.payload)[0]

    def i32(self) -> int:
        self._need(4)
        return struct.unpack_from("<i", self.payload)[0]

    def u32(self) -> int:
        self._need(4)
        return struct.unpack_from("<I", self.payload)[0]

    def decimal(self) -> float | None:
        raw = self.u16()
        if raw == DECIMAL_NAN:
            return None
        return struct.unpack("<h", struct.pack("<H", raw))[0] / 100.0

    def array(self) -> bytes:
        """Length-prefixed array; tolerant of firmware that reports a shorter buffer."""
        self._need(1)
        n = self.payload[0]
        return bytes(self.payload[1 : 1 + min(n, len(self.payload) - 1)])

    def string(self) -> str:
        data = self.array()
        # never-set strings arrive as zero-filled buffers
        end = data.find(b"\x00")
        if end != -1:
            data = data[:end]
        return data.decode("utf-8", errors="replace")

    def version(self) -> str:
        v = self.u16()
        return f"{v >> 8}.{v & 0xFF}"

    def date(self, offset: int = 0) -> datetime | None:
        if len(self.payload) < offset + 6:
            raise ProtocolError("date payload too short")
        sec, minute, hour, day, month, year = self.payload[offset : offset + 6]
        try:
            return datetime(
                2000 + year,
                month,
                day & 31,
                hour & 63,
                minute,
                sec,
                tzinfo=timezone.utc,
            )
        except ValueError:
            return None

    def wizard_info(self) -> WizardInfo:
        data = self.array()
        if len(data) < 5:
            raise ProtocolError("wizard info too short")
        return WizardInfo(data[0], data[1], data[2], data[3], data[4] * POWER_SCALE)

    def _need(self, n: int) -> None:
        if len(self.payload) < n:
            raise ProtocolError(
                f"payload of msg {self.msg_code} too short ({len(self.payload)} < {n})"
            )

    def __str__(self) -> str:
        name = (
            Msg(self.msg_code).name
            if self.msg_code in Msg._value2member_map_
            else str(self.msg_code)
        )
        return f"{self.msg_class}/{name} {self.payload.hex()}"


def parse_stream(data: bytes) -> list[Packet]:
    """Split a tunnel message into Dominion packets. Trailing garbage is dropped with a note."""
    packets: list[Packet] = []
    pos = 0
    while len(data) - pos >= HEADER_SIZE:
        msg_class, msg_code, length = HEADER.unpack_from(data, pos)
        start = pos + HEADER_SIZE
        if start + length > len(data):
            raise ProtocolError(
                f"packet at {pos} claims {length} bytes, only {len(data) - start} left"
            )
        packets.append(Packet(msg_class, msg_code, bytes(data[start : start + length])))
        pos = start + length
    return packets


# ---------------------------------------------------------------- encoding
def _build(msg_code: int, payload: bytes, msg_class: int | None = None) -> bytes:
    cls = MSG_CLASS_OF[msg_code] if msg_class is None else msg_class
    if len(payload) > 255:
        raise ValueError("payload too long")
    return (
        bytes([1 if not payload else 0])
        + HEADER.pack(cls, msg_code, len(payload))
        + payload
    )


def request(msg_code: int) -> bytes:
    """Read request for a single value."""
    return _build(msg_code, b"")


def write_u8(msg_code: int, value: int) -> bytes:
    return _build(msg_code, struct.pack("<B", value & 0xFF))


def write_bool(msg_code: int, value: bool) -> bytes:
    return write_u8(msg_code, 1 if value else 0)


def write_decimal(msg_code: int, value: float) -> bytes:
    return _build(msg_code, struct.pack("<h", int(round(value * 100))))


def write_array(msg_code: int, data: bytes) -> bytes:
    return _build(msg_code, bytes([len(data)]) + data)


def write_away_interval(start: datetime | None, end: datetime | None) -> bytes:
    """SCHEDULER_AWAY: two (valid_flag, 6-byte date) records."""
    out = bytearray()
    for d in (start, end):
        if d is None:
            out += b"\x00" + bytes(6)
        else:
            d = d.astimezone(timezone.utc)
            dow = d.isoweekday()  # Mon=1..Sun=7
            out += bytes(
                [
                    1,
                    d.second,
                    d.minute,
                    d.hour,
                    d.day | (dow << 5),
                    d.month,
                    d.year - 2000,
                ]
            )
    return _build(Msg.SCHEDULER_AWAY, bytes(out))
