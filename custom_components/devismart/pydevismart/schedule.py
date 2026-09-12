"""Weekly "at home" schedule of a DEVIreg Smart.

The thermostat stores, per day, up to 5 comfort ("at home") periods; the rest of
the day is economy ("asleep/away"). Each period is two bytes (start, end):

    bit 7      always 1 (0x00 0x00 = unused slot)
    bit 6      :30 flag
    bits 0-4   hour (0-24)

The 7x10 byte table is transported in two messages: SCHEDULER_WEEK carries the
first 4 bytes (periods 1-2) of every day, SCHEDULER_WEEK_2 the remaining 6 bytes
(periods 3-5). Days are Monday..Sunday.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
PERIODS_PER_DAY = 5
PART1_BYTES = 4  # per day
PART2_BYTES = 6  # per day
PART1_LEN = 7 * PART1_BYTES  # 28
PART2_LEN = 7 * PART2_BYTES  # 42

_TIME_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")


@dataclass(frozen=True)
class Period:
    start: int  # minutes since midnight, multiple of 30
    end: int  # minutes since midnight, multiple of 30, end > start, end <= 1440

    def __str__(self) -> str:
        return f"{_fmt(self.start)}-{_fmt(self.end)}"


def _fmt(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _parse_time(text: str) -> int:
    m = _TIME_RE.match(text)
    if not m:
        raise ValueError(f"invalid time {text!r}, expected HH:MM")
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 24) or mi not in (0, 30) or (h == 24 and mi != 0):
        raise ValueError(f"time {text!r} must be on a 30-minute boundary between 00:00 and 24:00")
    return h * 60 + mi


def _encode_time(minutes: int) -> int:
    return 0x80 | (0x40 if minutes % 60 == 30 else 0) | (minutes // 60)


def _decode_time(b: int) -> int:
    if not b & 0x80:
        raise ValueError(f"invalid schedule byte {b:#x}")
    return (b & 0x1F) * 60 + (30 if b & 0x40 else 0)


@dataclass(frozen=True)
class WeekSchedule:
    days: dict[str, tuple[Period, ...]] = field(default_factory=dict)

    # ------------------------------------------------------------- building
    @classmethod
    def from_dict(cls, data: dict[str, list[str]]) -> WeekSchedule:
        """{"mon": ["06:00-08:00", "16:00-22:30"], ...}; missing days are empty (economy all day)."""
        days: dict[str, tuple[Period, ...]] = {}
        unknown = set(k.lower() for k in data) - set(DAYS)
        if unknown:
            raise ValueError(f"unknown day(s): {sorted(unknown)}; use {DAYS}")
        for day in DAYS:
            spans = data.get(day) or data.get(day.upper()) or data.get(day.capitalize()) or []
            periods = []
            for span in spans:
                if isinstance(span, dict):
                    start, end = span["start"], span["end"]
                else:
                    if "-" not in span:
                        raise ValueError(f"{day}: period {span!r} must look like HH:MM-HH:MM")
                    start, end = span.split("-", 1)
                periods.append(Period(_parse_time(start), _parse_time(end)))
            days[day] = cls._validate_day(day, periods)
        return cls(days)

    @staticmethod
    def _validate_day(day: str, periods: list[Period]) -> tuple[Period, ...]:
        if len(periods) > PERIODS_PER_DAY:
            raise ValueError(f"{day}: at most {PERIODS_PER_DAY} periods per day")
        for p in periods:
            if p.end <= p.start:
                raise ValueError(f"{day}: period {p} ends before it starts")
        ordered = sorted(periods, key=lambda p: p.start)
        for a, b in zip(ordered, ordered[1:], strict=False):
            if b.start < a.end:
                raise ValueError(f"{day}: periods {a} and {b} overlap")
        return tuple(ordered)

    def to_dict(self) -> dict[str, list[str]]:
        return {day: [str(p) for p in self.days.get(day, ())] for day in DAYS}

    # -------------------------------------------------------------- wire
    @classmethod
    def from_parts(cls, part1: bytes, part2: bytes) -> WeekSchedule:
        if len(part1) != PART1_LEN or len(part2) != PART2_LEN:
            raise ValueError(
                f"schedule parts must be {PART1_LEN} and {PART2_LEN} bytes, got {len(part1)} and {len(part2)}"
            )
        days: dict[str, tuple[Period, ...]] = {}
        for i, day in enumerate(DAYS):
            raw = part1[i * PART1_BYTES : (i + 1) * PART1_BYTES] + part2[i * PART2_BYTES : (i + 1) * PART2_BYTES]
            periods = []
            for k in range(PERIODS_PER_DAY):
                s, e = raw[2 * k], raw[2 * k + 1]
                if s == 0 and e == 0:
                    continue
                periods.append(Period(_decode_time(s), _decode_time(e)))
            days[day] = tuple(sorted(periods, key=lambda p: p.start))
        return cls(days)

    def to_parts(self) -> tuple[bytes, bytes]:
        part1 = bytearray()
        part2 = bytearray()
        for day in DAYS:
            raw = bytearray(2 * PERIODS_PER_DAY)
            for k, p in enumerate(self.days.get(day, ())):
                raw[2 * k] = _encode_time(p.start)
                raw[2 * k + 1] = _encode_time(p.end)
            part1 += raw[:PART1_BYTES]
            part2 += raw[PART1_BYTES:]
        return bytes(part1), bytes(part2)

    def is_home(self, day_index: int, minutes: int) -> bool:
        """True if the schedule says "at home" for weekday index (0=Mon) at minutes since midnight."""
        return any(p.start <= minutes < p.end for p in self.days.get(DAYS[day_index], ()))
