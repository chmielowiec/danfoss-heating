import pytest

from pydevismart.schedule import PART1_LEN, PART2_LEN, Period, WeekSchedule

SAMPLE1 = bytes.fromhex("868890d6868890d6868890d6868890d6868890d687d6000087d60000")
SAMPLE2 = bytes(PART2_LEN)


def test_decode_sample_from_java_project():
    ws = WeekSchedule.from_parts(SAMPLE1, SAMPLE2)
    d = ws.to_dict()
    assert d["mon"] == ["06:00-08:00", "16:00-22:30"]
    assert d["fri"] == ["06:00-08:00", "16:00-22:30"]
    assert d["sat"] == ["07:00-22:30"] and d["sun"] == ["07:00-22:30"]
    assert ws.is_home(0, 7 * 60) and not ws.is_home(0, 12 * 60) and ws.is_home(5, 22 * 60)


def test_roundtrip_and_third_period_lands_in_part2():
    ws = WeekSchedule.from_dict(
        {
            "mon": ["06:00-08:00", "12:00-13:30", "16:00-22:30", "23:00-24:00"],
            "sun": [{"start": "08:00", "end": "10:00"}],
        }
    )
    p1, p2 = ws.to_parts()
    assert len(p1) == PART1_LEN and len(p2) == PART2_LEN
    assert p1[:4] == bytes([0x86, 0x88, 0x8C, 0xCD])  # 06:00,08:00,12:00,13:30
    assert p2[:4] == bytes([0x90, 0xD6, 0x97, 0x98])  # 16:00,22:30,23:00,24:00
    assert WeekSchedule.from_parts(p1, p2) == ws
    assert WeekSchedule.from_parts(*WeekSchedule.from_parts(SAMPLE1, SAMPLE2).to_parts()).to_parts() == (
        SAMPLE1,
        SAMPLE2,
    )


def test_validation():
    with pytest.raises(ValueError, match="overlap"):
        WeekSchedule.from_dict({"mon": ["06:00-09:00", "08:00-10:00"]})
    with pytest.raises(ValueError, match="at most 5"):
        WeekSchedule.from_dict({"mon": [f"{h:02d}:00-{h:02d}:30" for h in range(6)]})
    with pytest.raises(ValueError, match="30-minute"):
        WeekSchedule.from_dict({"mon": ["06:15-08:00"]})
    with pytest.raises(ValueError, match="ends before"):
        WeekSchedule.from_dict({"mon": ["08:00-06:00"]})
    with pytest.raises(ValueError, match="unknown day"):
        WeekSchedule.from_dict({"monday": ["06:00-08:00"]})
    # unsorted input is normalised
    ws = WeekSchedule.from_dict({"tue": ["16:00-18:00", "06:00-08:00"]})
    assert ws.days["tue"] == (Period(360, 480), Period(960, 1080))
