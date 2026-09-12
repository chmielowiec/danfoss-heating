import struct
from datetime import datetime, timezone

import pytest

from pydevismart import dominion as dom
from pydevismart.errors import ProtocolError


def test_parse_stream_multiple_and_truncated():
    good = dom.HEADER.pack(6, dom.Msg.HEATING_TEMPERATURE_FLOOR, 2) + struct.pack(
        "<h", 2288
    )
    good2 = dom.HEADER.pack(5, dom.Msg.SYSTEM_HEATING_INFO, 1) + b"\x01"
    pk = dom.parse_stream(good + good2)
    assert [p.msg_code for p in pk] == [
        dom.Msg.HEATING_TEMPERATURE_FLOOR,
        dom.Msg.SYSTEM_HEATING_INFO,
    ]
    assert pk[0].decimal() == 22.88 and pk[1].bool() is True
    with pytest.raises(ProtocolError):
        dom.parse_stream(good[:-1])


def test_decimal_nan_and_negative():
    p = dom.Packet(6, 1, struct.pack("<H", 0x8000))
    assert p.decimal() is None
    p = dom.Packet(6, 1, struct.pack("<h", -550))
    assert p.decimal() == -5.5


def test_string_variants():
    assert dom.Packet(5, 1, bytes([0])).string() == ""
    assert dom.Packet(5, 1, bytes([32]) + bytes(32)).string() == ""
    assert (
        dom.Packet(5, 1, bytes([32]) + b"Kitchen".ljust(32, b"\0")).string()
        == "Kitchen"
    )
    # length byte larger than data: tolerated
    assert dom.Packet(5, 1, bytes([32]) + b"Kit").string() == "Kit"
    with pytest.raises(ProtocolError):
        dom.Packet(5, 1, b"").string()


def test_write_encoders():
    assert dom.request(dom.Msg.HEATING_TEMPERATURE_FLOOR) == bytes.fromhex(
        "01 06 7272 00"
    )
    assert dom.write_decimal(dom.Msg.SCHEDULER_SETPOINT_MANUAL, 21.5) == bytes.fromhex(
        "00 07 9472 02 6608"
    )
    assert dom.write_bool(dom.Msg.SYSTEM_WINDOW_OPEN, True) == bytes.fromhex(
        "00 05 3a72 01 01"
    )
    away = dom.write_away_interval(None, None)
    assert len(away) == 1 + 4 + 14 and away[4] == 14


def test_away_date_encoding():
    d = datetime(
        2026, 9, 12, 19, 30, 5, tzinfo=timezone.utc
    )  # Saturday -> isoweekday 6
    pkt = dom.write_away_interval(d, None)
    rec = pkt[5:12]
    assert rec[0] == 1 and rec[1:4] == bytes([5, 30, 19])
    assert rec[4] == 12 | (6 << 5) and rec[5] == 9 and rec[6] == 26
    parsed = dom.Packet(7, dom.Msg.SCHEDULER_AWAY, pkt[5:]).date(1)
    assert parsed == d
