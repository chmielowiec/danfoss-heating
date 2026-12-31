"""Icon room mapping and commands, using no real controller or credentials."""

from struct import pack
from unittest.mock import AsyncMock, call

import pytest

from pydevismart import icon as icon_module
from pydevismart.dominion import Packet
from pydevismart.errors import ProtocolError
from pydevismart.icon import IconController, IconRoom
from pydevismart.manager import GridManager


async def test_icon_setpoint_is_confirmed_by_matching_preset_report():
    icon = IconController(GridManager(bytes(32)), bytes(32))
    icon._send = AsyncMock()
    await icon._handle_packet(Packet(99, 29250, b"\x05Salon"))
    await icon._handle_packet(Packet(100, 29250, b"\x00"))
    assert list(icon.rooms) == [0]
    await icon._handle_packet(Packet(99, 768, pack("<h", 2050)))
    assert not icon.ready.is_set()
    with pytest.raises(ProtocolError):
        await icon.set_temperature(0, 22.5)
    await icon._handle_packet(Packet(99, 4106, b"\x02"))
    await icon._handle_packet(Packet(99, 1291, pack("<h", 2100)))
    await icon._handle_packet(Packet(99, 1289, pack("<h", 2350)))
    await icon._handle_packet(Packet(99, 816, pack("<h", 2000)))
    assert icon.ready.is_set()
    assert icon.rooms[0].target_temperature == 21
    assert icon.rooms[0].reported_target == 20
    icon._send.reset_mock()
    await icon.set_temperature(0, 22.5)
    assert icon._send.await_args_list == [call(99, 1291, pack("<h", 2250)), call(99, 1291)]
    assert icon.rooms[0].target_temperature == 21
    await icon._handle_packet(Packet(99, 1291, pack("<h", 2250)))
    assert icon.rooms[0].target_temperature == 22.5


@pytest.mark.parametrize("retry_value", [2200, 2150, None])
async def test_icon_retries_the_preset_read_if_not_confirmed(monkeypatch, retry_value):
    monkeypatch.setattr(icon_module, "SETPOINT_CONFIRM_TIMEOUT", 0.01)
    icon = IconController(GridManager(bytes(32)), bytes(32))
    icon.rooms[0] = IconRoom(0, "Salon", preset="home", target_temperature=21, setpoints={"home": 21})
    reads = 0

    async def simulate_reply(msg_class, code, payload=b""):
        nonlocal reads
        if code != 1289 or payload:
            return
        reads += 1
        if reads == 1:
            await icon._handle_packet(Packet(99, 816, pack("<h", 2200)))
            await icon._handle_packet(Packet(99, 1289, pack("<h", 2100)))
        elif retry_value is not None:
            await icon._handle_packet(Packet(99, 1289, pack("<h", retry_value)))

    icon._send = AsyncMock(side_effect=simulate_reply)
    if retry_value == 2200:
        await icon.set_temperature_confirmed(0, 22, preset="home")
    else:
        with pytest.raises(ProtocolError, match="setpoint"):
            await icon.set_temperature_confirmed(0, 22, preset="home")
    assert reads == 2
    assert icon.rooms[0].target_temperature == (retry_value or 2100) / 100
