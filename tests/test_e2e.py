import asyncio

import pytest

from pydevismart import dominion as dom
from pydevismart.device import MODE_MANUAL, MODE_OFF, DeviSmartDevice
from pydevismart.errors import GridError
from pydevismart.manager import GridManager
from pydevismart.sdg.grid import Endpoint

from .fake_grid import FakeGrid

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def fake():
    g = FakeGrid()
    await g.start()
    yield g
    await g.stop()


def _manager(fake: FakeGrid) -> GridManager:
    from pydevismart import crypto

    return GridManager(
        crypto.create_private_key(),
        endpoints=(Endpoint("127.0.0.1", fake.grid_port),),
        timeout=5,
    )


async def test_grid_handshake_and_refusal(fake):
    mgr = _manager(fake)
    grid = await mgr.grid()
    assert grid.connected
    with pytest.raises(GridError):
        await grid.call_remote(bytes(32), "dominion-1.0")
    await mgr.close()
    assert not grid.connected


async def test_device_receives_state_and_writes(fake):
    mgr = _manager(fake)
    dev = DeviSmartDevice(mgr.grid, fake.device_pk, name="bath", backoff_min=0.2)
    updates = []
    dev.add_listener(lambda d: updates.append(d.state))
    await dev.start()
    assert await dev.wait_for_state(5)
    s = dev.state
    assert s.connected
    assert s.serial_number == 10213154
    assert s.firmware == "1.0.127"
    assert s.hardware == "3.1"
    assert s.room_name == "Bathroom"
    assert s.house_name == ""  # zero-filled buffer decodes to empty string
    assert s.wifi_ssid == ""  # zero-length string does not crash the parser
    assert s.temperature_floor == 24.5 and s.temperature_room == 22.1
    assert s.regulation_type == dom.RegulationType.ROOM_AND_FLOOR
    assert s.current_temperature == 22.1  # room sensor drives regulation in room+floor mode
    assert s.output_power_w == 1000
    assert s.mode == "schedule" and s.control_state_name == "at_home"
    assert s.target_temperature == 23.0
    assert s.heating is True
    assert s.wifi_strength_dbm == -51
    assert s.energy_kwh(s.relay_on_time_7d_s) == 5.0

    await dev.set_mode(MODE_MANUAL)
    await asyncio.sleep(0.3)
    assert dev.state.mode == "manual" and dev.state.target_temperature == 21.0
    await dev.set_target_temperature(22.5)
    await asyncio.sleep(0.3)
    assert dev.state.setpoint_manual == 22.5
    assert (
        dom.Msg.SCHEDULER_SETPOINT_MANUAL,
        (2250).to_bytes(2, "little"),
    ) in fake.thermostat.writes

    await dev.set_mode(MODE_OFF)
    await asyncio.sleep(0.3)
    assert dev.state.mode == "off" and dev.state.target_temperature is None
    # leaving OFF requires the OFF_STATE_OFF cancel command first
    await dev.set_mode(MODE_MANUAL)
    await asyncio.sleep(0.3)
    cmds = [p[0] for c, p in fake.thermostat.writes if c == dom.Msg.SCHEDULER_CONTROL_MODE]
    assert cmds[-2:] == [
        dom.ControlModeCmd.OFF_STATE_OFF,
        dom.ControlModeCmd.WEEKLY_SCHEDULE_OFF,
    ]
    assert dev.state.mode == "manual"

    with pytest.raises(ValueError):
        await dev.set_target_temperature(80)

    await dev.stop()
    assert not dev.state.connected
    await mgr.close()


async def test_reconnect_after_grid_drop(fake):
    mgr = _manager(fake)
    dev = DeviSmartDevice(mgr.grid, fake.device_pk, name="bath", backoff_min=0.2, backoff_max=0.5)
    await dev.start()
    assert await dev.wait_for_state(5)
    assert fake.device_sessions == 1
    await fake.kill_grid_connections()
    # device session is torn down when the grid dies, then re-established via a fresh grid connection
    for _ in range(100):
        await asyncio.sleep(0.1)
        if fake.device_sessions >= 2 and dev.state.connected:
            break
    assert fake.device_sessions >= 2
    assert dev.state.connected
    assert mgr.current is not None and mgr.current.connected
    await dev.stop()
    await mgr.close()


async def test_watchdog_reconnects_silent_device(fake):
    fake.drop_device_data = True
    mgr = _manager(fake)
    dev = DeviSmartDevice(
        mgr.grid,
        fake.device_pk,
        name="bath",
        idle_ping=0.3,
        idle_timeout=0.8,
        backoff_min=0.1,
    )
    # the session loop polls every 5 s; shorten via monkeypatch of sleep granularity
    import pydevismart.device as devmod

    orig_sleep = devmod.asyncio.sleep

    async def fast_sleep(t):
        await orig_sleep(min(t, 0.1))

    devmod.asyncio.sleep = fast_sleep  # type: ignore[attr-defined]
    errors = []
    dev.add_listener(lambda d: errors.append(d.last_error) if d.last_error else None)
    try:
        await dev.start()
        for _ in range(100):
            await orig_sleep(0.1)
            if fake.device_sessions >= 2:
                break
        assert fake.device_sessions >= 2, "watchdog did not reconnect a silent device"
        assert any("no data" in e for e in errors)
    finally:
        devmod.asyncio.sleep = orig_sleep  # type: ignore[attr-defined]
        await dev.stop()
        await mgr.close()


async def test_refused_peer_keeps_retrying(fake):
    fake.refuse_calls = True
    mgr = _manager(fake)
    dev = DeviSmartDevice(mgr.grid, fake.device_pk, name="bath", backoff_min=0.1, backoff_max=0.2)
    await dev.start()
    await asyncio.sleep(0.6)
    assert not dev.state.connected
    assert dev.last_error and "refused" in dev.last_error
    fake.refuse_calls = False
    assert await dev.wait_for_state(5)
    await dev.stop()
    await mgr.close()


async def test_grid_survives_quiet_periods_longer_than_socket_timeout(fake):
    """Regression: recv(timeout=None) must wait indefinitely, not fall back to the 10 s socket timeout."""
    from pydevismart import crypto

    mgr = GridManager(crypto.create_private_key(), endpoints=(Endpoint("127.0.0.1", fake.grid_port),), timeout=0.5)
    grid = await mgr.grid()
    grid.ping_interval = 2.0  # grid stays silent for 2 s > 0.5 s socket timeout between pings
    await asyncio.sleep(3.5)
    assert grid.connected, grid.closed.result() if grid.closed.done() else None
    await mgr.close()


async def test_schedule_read_and_write(fake):
    from pydevismart.schedule import WeekSchedule

    mgr = _manager(fake)
    dev = DeviSmartDevice(mgr.grid, fake.device_pk, name="bath", backoff_min=0.2)
    await dev.start()
    assert await dev.wait_for_state(5)
    for _ in range(20):
        if dev.state.schedule is not None:
            break
        await asyncio.sleep(0.1)
    assert dev.state.schedule.to_dict()["mon"] == ["06:00-08:00", "16:00-22:30"]

    new = WeekSchedule.from_dict({"mon": ["05:00-07:30", "18:00-23:00", "23:30-24:00"], "sat": ["08:00-20:00"]})
    await dev.set_schedule(new)
    for _ in range(30):
        await asyncio.sleep(0.1)
        if dev.state.schedule == new:
            break
    assert dev.state.schedule == new
    codes = [c for c, _ in fake.thermostat.writes]
    assert dom.Msg.SCHEDULER_WEEK in codes and dom.Msg.SCHEDULER_WEEK_2 in codes
    await dev.stop()
    await mgr.close()
