"""Home Assistant integration tests against the in-process fake grid."""

from __future__ import annotations

import asyncio
import json
from struct import pack
from unittest.mock import patch

import pytest
from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ATTR_PRESET_MODE,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_PRESET_MODE,
    SERVICE_SET_TEMPERATURE,
    HVACAction,
    HVACMode,
)
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import ATTR_ENTITY_ID, ATTR_TEMPERATURE, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.devismart.const import (
    CONF_HOUSE_NAME,
    CONF_HOUSE_PEER_ID,
    CONF_OTP,
    CONF_PEER_ID,
    CONF_PRIVATE_KEY,
    CONF_ROOMS,
    CONF_USER_NAME,
    DOMAIN,
)
from custom_components.devismart.pydevismart import crypto
from custom_components.devismart.pydevismart.discovery import HouseConfig, Room
from custom_components.devismart.pydevismart.dominion import CONFIG_PROTOCOL_NAME, Msg, MsgClass, Packet
from custom_components.devismart.pydevismart.errors import GridError, PairingError, ProtocolError
from custom_components.devismart.pydevismart.sdg.grid import Endpoint
from pydevismart.dominion import HEADER

from .fake_grid import FakeGrid, FakeThermostat

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
async def fake():
    g = FakeGrid()
    await g.start()
    with patch("custom_components.devismart.pydevismart.manager.DANFOSS_GRID", (Endpoint("127.0.0.1", g.grid_port),)):
        yield g
    await g.stop()


class FakeIcon(FakeThermostat):
    def _pkt(self, code: int) -> bytes:
        payload = self.values[code]
        if code in (Msg.GLOBAL_HARDWAREREVISION, Msg.GLOBAL_SOFTWAREREVISION, Msg.GLOBAL_SOFTWAREBUILDREVISION):
            return HEADER.pack(MsgClass.DEVICEGLOBAL, code, len(payload)) + payload
        return HEADER.pack(99, code, len(payload)) + payload

    def initial_dump(self) -> bytes:
        return b""  # Verify that Icon state and metadata are requested explicitly.

    def handle(self, data: bytes) -> bytes:
        # Only room zero is installed; ignore requests to other room classes.
        return super().handle(data) if data[1] in (MsgClass.DEVICEGLOBAL, 99) else b""


async def test_icon_entry_discovers_room_and_confirms_temperature(hass: HomeAssistant, fake: FakeGrid):
    icon = FakeIcon()
    icon.values = {
        29250: b"\x05Salon",
        768: pack("<h", 2050),
        816: pack("<h", 2000),
        4106: b"\x00",
        4115: b"\x01",
        1289: pack("<h", 2100),
        1290: pack("<h", 1800),
        1291: pack("<h", 1900),
        1008: b"\x00\x00",
        4144: b"\x80",
        Msg.GLOBAL_HARDWAREREVISION: pack("<H", 0x0301),
        Msg.GLOBAL_SOFTWAREREVISION: pack("<H", 0x0102),
        Msg.GLOBAL_SOFTWAREBUILDREVISION: pack("<H", 127),
    }
    fake.thermostat = icon
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "icon"})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PRIVATE_KEY: crypto.create_private_key().hex(), CONF_PEER_ID: fake.device_pk.hex()}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    await hass.async_block_till_done()
    try:
        controller = entry.runtime_data.icon
        await asyncio.wait_for(controller.ready.wait(), 12)
        await hass.async_block_till_done()
        state = hass.states.get("climate.salon")
        assert state is not None
        assert state.state == HVACMode.HEAT
        assert state.attributes[ATTR_TEMPERATURE] == 21

        registry = er.async_get(hass)
        devices = dr.async_get(hass)
        hub_id = f"icon_{fake.device_pk.hex()}"
        room_id = f"{hub_id}_0"
        connection_id = registry.async_get_entity_id("binary_sensor", DOMAIN, f"{hub_id}_connectivity")
        assert connection_id is not None
        hub = devices.async_get(registry.async_get(connection_id).device_id)
        assert hub is not None
        assert (hub.sw_version, hub.hw_version) == ("1.2.127", "3.1")
        room = devices.async_get(registry.async_get(state.entity_id).device_id)
        assert room is not None and room.via_device_id == hub.id
        assert hass.states.get(connection_id).state == "on"

        assert state.attributes["reported_target_temperature"] == 20.0
        await controller._handle_packet(Packet(99, 816, pack("<H", 0x8000)))
        assert hass.states.get(state.entity_id).attributes["reported_target_temperature"] is None
        assert hass.states.get(state.entity_id).attributes[ATTR_TEMPERATURE] == 21

        heating_id = registry.async_get_entity_id("binary_sensor", DOMAIN, f"icon_{fake.device_pk.hex()}_0_heating")
        assert heating_id is not None
        assert registry.async_get(heating_id).device_id == registry.async_get(state.entity_id).device_id
        assert hass.states.get(heating_id).state == "on"
        await controller._handle_packet(Packet(99, 4115, b"\x00"))
        assert hass.states.get(heating_id).state == "off"
        await controller._handle_packet(Packet(99, 4115, b"\x02"))
        assert hass.states.get(heating_id).state == "off"

        problem_id = registry.async_get_entity_id("binary_sensor", DOMAIN, f"{room_id}_communication_problem")
        assert problem_id is not None
        assert hass.states.get(problem_id).state == "off"
        await controller._handle_packet(Packet(99, 1008, b"\x01\x01"))
        assert hass.states.get(problem_id).state == "on"
        assert hass.states.get(connection_id).state == "on"
        await controller._handle_packet(Packet(99, 1008, b"\x02\x01"))
        assert hass.states.get(problem_id).state == "unknown"

        duty_id = registry.async_get_entity_id("sensor", DOMAIN, f"{room_id}_output_duty_cycle")
        assert duty_id is not None
        assert registry.async_get(duty_id).disabled_by == er.RegistryEntryDisabler.INTEGRATION
        assert controller.rooms[0].output_duty_cycle == 50.2

        for preset, temp in [("home", 21), ("away", 18), ("sleep", 19)]:
            number_id = registry.async_get_entity_id("number", DOMAIN, f"{room_id}_setpoint_{preset}")
            assert number_id is not None
            assert float(hass.states.get(number_id).state) == temp

        sleep_id = registry.async_get_entity_id("number", DOMAIN, f"{room_id}_setpoint_sleep")
        confirmed = asyncio.Event()

        def check_setpoint() -> None:
            if controller.rooms[0].setpoints.get("sleep") == 19.5:
                confirmed.set()

        unsubscribe = controller.subscribe(check_setpoint)
        try:
            await hass.services.async_call(
                "number", "set_value", {ATTR_ENTITY_ID: sleep_id, "value": 19.5}, blocking=True
            )
            await asyncio.wait_for(confirmed.wait(), 5)
            assert (1291, pack("<h", 1950)) in icon.writes
            assert float(hass.states.get(sleep_id).state) == 19.5
            assert controller.rooms[0].preset == "home"
            assert hass.states.get(state.entity_id).attributes[ATTR_TEMPERATURE] == 21
        finally:
            unsubscribe()

        confirmed.clear()
        icon.values[816] = pack("<h", 2150)

        def check_active_setpoint() -> None:
            room = controller.rooms[0]
            if room.target_temperature == 22 and room.reported_target == 21.5:
                confirmed.set()

        unsubscribe = controller.subscribe(check_active_setpoint)
        second_pending = asyncio.Event()

        @callback
        def watch_second_request(event):
            if event.data["new_state"].attributes.get(ATTR_TEMPERATURE) == 22.5:
                second_pending.set()

        untrack = async_track_state_change_event(hass, [state.entity_id], watch_second_request)
        try:
            begun = asyncio.Event()
            release = asyncio.Event()
            set_temperature = controller.set_temperature_confirmed

            async def delay_confirmation(number, temperature, *, preset):
                if temperature == 22.5:
                    assert hass.states.get(state.entity_id).attributes[ATTR_TEMPERATURE] == 22.5
                    raise ProtocolError("Icon did not confirm the requested setpoint")
                begun.set()
                await release.wait()
                await set_temperature(number, temperature, preset=preset)

            async def set_climate_temperature(temperature):
                await hass.services.async_call(
                    CLIMATE_DOMAIN,
                    SERVICE_SET_TEMPERATURE,
                    {ATTR_ENTITY_ID: state.entity_id, ATTR_TEMPERATURE: temperature},
                    blocking=True,
                )

            async def rejected_request():
                with pytest.raises(HomeAssistantError, match="did not confirm"):
                    await set_climate_temperature(22.5)

            with patch.object(controller, "set_temperature_confirmed", side_effect=delay_confirmation):
                async with asyncio.TaskGroup() as tasks:
                    tasks.create_task(set_climate_temperature(22))
                    await asyncio.wait_for(begun.wait(), 5)
                    assert hass.states.get(state.entity_id).attributes[ATTR_TEMPERATURE] == 22
                    assert controller.rooms[0].target_temperature == 21
                    tasks.create_task(rejected_request())
                    await asyncio.wait_for(second_pending.wait(), 5)
                    assert controller.rooms[0].target_temperature == 21
                    release.set()
            await asyncio.wait_for(confirmed.wait(), 5)
            assert (1289, pack("<h", 2200)) in icon.writes
            assert hass.states.get(state.entity_id).attributes[ATTR_TEMPERATURE] == 22
            assert hass.states.get(state.entity_id).attributes["reported_target_temperature"] == 21.5
        finally:
            unsubscribe()
            untrack()

        await controller.stop()
        assert hass.states.get(connection_id).state == "off"
        assert hass.states.get(problem_id).state == STATE_UNAVAILABLE
        assert hass.states.get(state.entity_id).state == STATE_UNAVAILABLE
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("step_id", ["icon_pair", "icon_pair_ios"])
async def test_icon_share_home(hass: HomeAssistant, fake: FakeGrid, step_id):
    icon = FakeIcon()
    icon.values = {29250: b"\x05Salon", 768: pack("<h", 2050), 4106: b"\x00", 1289: pack("<h", 2100)}
    fake.thermostat = icon
    phone_id = bytes(range(32))
    config = json.dumps({"houseName": "Test Icon", "housePeerId": f" {fake.device_pk.hex().upper()} "}).encode()
    discovery = "custom_components.devismart.pydevismart.discovery"
    grid_class = "custom_components.devismart.pydevismart.sdg.grid.GridConnection"

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    flow_id = result["flow_id"]
    result = await hass.config_entries.flow.async_configure(flow_id, {"next_step_id": step_id})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == step_id

    with (
        patch(f"{discovery}.PairingConnection", autospec=True) as pairing,
        patch(f"{discovery}.PeerConnection", autospec=True) as peer,
        patch(f"{grid_class}.accept_incoming_call", autospec=True) as accept_call,
    ):
        pairing.return_value.pair.side_effect = [GridError("expired code"), phone_id, phone_id]
        peer.return_value.recv.side_effect = [
            b'{"housePeerId":"invalid"}',
            pack("<II", 0, len(config)) + config[:12],
            config[12:],
        ]

        for otp in ("123-456-789", "234-567-890"):
            result = await hass.config_entries.flow.async_configure(flow_id, {CONF_OTP: otp, CONF_USER_NAME: "HA"})
            assert result["type"] is FlowResultType.FORM
            assert result["errors"] == {"base": "cannot_pair_icon"}

        result = await hass.config_entries.flow.async_configure(flow_id, {CONF_OTP: "345-678-901", CONF_USER_NAME: "HA"})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["title"] == "Test Icon"
        entry = result["result"]
        assert entry.unique_id == f"icon_{fake.device_pk.hex()}"
        key = bytes.fromhex(entry.data[CONF_PRIVATE_KEY])
        assert entry.data == {"device_type": "icon", CONF_PRIVATE_KEY: key.hex(), CONF_PEER_ID: fake.device_pk.hex()}
        assert all(call.args[0].public_key == crypto.public_key(key) for call in pairing.call_args_list)
        assert pairing.return_value.close.await_count == 3
        assert peer.return_value.close.await_count == 2
        if step_id == "icon_pair_ios":
            peer.return_value.accept.assert_awaited_with(accept_call.return_value, phone_id)
            peer.return_value.connect.assert_not_awaited()
        else:
            peer.return_value.connect.assert_awaited_with(phone_id, CONFIG_PROTOCOL_NAME)
            accept_call.assert_not_awaited()
        assert json.loads(peer.return_value.send.await_args.args[0]) == {
            "phoneName": "HA",
            "phonePublicKey": crypto.public_key(key).hex(),
            "chunkedMessage": True,
        }

    try:
        await hass.async_block_till_done()
        await asyncio.wait_for(entry.runtime_data.icon.ready.wait(), 12)
        await hass.async_block_till_done()
        assert hass.states.get("climate.salon").attributes[ATTR_TEMPERATURE] == 21

        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        flow_id = result["flow_id"]
        await hass.config_entries.flow.async_configure(flow_id, {"next_step_id": "icon"})
        result = await hass.config_entries.flow.async_configure(
            flow_id, {CONF_PRIVATE_KEY: key.hex(), CONF_PEER_ID: fake.device_pk.hex()}
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)


def _entry(fake: FakeGrid) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Test house",
        unique_id="house-1",
        data={
            CONF_PRIVATE_KEY: crypto.create_private_key().hex(),
            CONF_USER_NAME: "HA",
            CONF_HOUSE_NAME: "Test house",
            CONF_HOUSE_PEER_ID: None,
            CONF_ROOMS: [{"name": "Bathroom", "peer_id": fake.device_pk.hex()}],
        },
    )


async def _setup(hass: HomeAssistant, fake: FakeGrid) -> MockConfigEntry:
    entry = _entry(fake)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _devireg_entity_id(hass: HomeAssistant, fake: FakeGrid, domain: str, key: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{fake.device_pk.hex()}_{key}")
    assert entity_id is not None
    return entity_id


async def test_setup_entities_and_services(hass: HomeAssistant, fake: FakeGrid):
    entry = await _setup(hass, fake)
    ent = _devireg_entity_id(hass, fake, CLIMATE_DOMAIN, "climate")
    climate = hass.states.get(ent)
    assert climate is not None, [s.entity_id for s in hass.states.async_all()]
    assert climate.state == HVACMode.HEAT
    assert climate.attributes["current_temperature"] == 22.1
    assert climate.attributes["temperature"] == 23.0
    assert climate.attributes["preset_mode"] == "schedule"
    assert climate.attributes["hvac_action"] == HVACAction.HEATING
    assert hass.states.get(_devireg_entity_id(hass, fake, "sensor", "temperature_floor")).state == "24.5"
    assert hass.states.get(_devireg_entity_id(hass, fake, "sensor", "energy_7d")).state == "5.0"
    assert hass.states.get(_devireg_entity_id(hass, fake, "binary_sensor", "heating")).state == "on"
    assert hass.states.get(_devireg_entity_id(hass, fake, "select", "mode")).state == "schedule"

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: ent, ATTR_PRESET_MODE: "manual"},
        blocking=True,
    )
    await asyncio.sleep(0.3)
    await hass.async_block_till_done()
    assert hass.states.get(ent).attributes["preset_mode"] == "manual"

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: ent, ATTR_TEMPERATURE: 19.5},
        blocking=True,
    )
    await asyncio.sleep(0.3)
    await hass.async_block_till_done()
    assert hass.states.get(ent).attributes["temperature"] == 19.5
    assert hass.states.get(_devireg_entity_id(hass, fake, "number", "setpoint_manual")).state == "19.5"

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: ent, ATTR_HVAC_MODE: HVACMode.OFF},
        blocking=True,
    )
    await asyncio.sleep(0.3)
    await hass.async_block_till_done()
    st = hass.states.get(ent)
    assert st.state == HVACMode.OFF and st.attributes["hvac_action"] == HVACAction.OFF

    # Kill the grid: entities go unavailable, then recover without any HA reload
    await fake.kill_grid_connections()
    for _ in range(50):
        await asyncio.sleep(0.1)
        if hass.states.get(ent).state == STATE_UNAVAILABLE:
            break
    assert hass.states.get(ent).state == STATE_UNAVAILABLE
    for _ in range(150):
        await asyncio.sleep(0.1)
        await hass.async_block_till_done()
        if hass.states.get(ent).state != STATE_UNAVAILABLE:
            break
    assert hass.states.get(ent).state == HVACMode.OFF

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_config_flow_pairing(hass: HomeAssistant, fake: FakeGrid):
    house = HouseConfig("My flat", None, (Room("Bathroom", fake.device_pk.hex()),))
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "pair"})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "pair"

    with patch("custom_components.devismart.config_flow.pair_and_fetch_config", side_effect=PairingError("nope")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USER_NAME: "HA", CONF_OTP: "123-456-789"}
        )
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"base": "invalid_otp"}

    with patch("custom_components.devismart.config_flow.pair_and_fetch_config", return_value=house):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USER_NAME: "HA", CONF_OTP: "123456789"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "My flat"
    assert result["data"][CONF_ROOMS] == [{"name": "Bathroom", "peer_id": fake.device_pk.hex()}]
    assert len(result["data"][CONF_PRIVATE_KEY]) == 64
    assert hass.states.get(_devireg_entity_id(hass, fake, CLIMATE_DOMAIN, "climate")) is not None


async def test_schedule_services(hass: HomeAssistant, fake: FakeGrid):
    from homeassistant.exceptions import ServiceValidationError

    await _setup(hass, fake)
    ent = _devireg_entity_id(hass, fake, CLIMATE_DOMAIN, "climate")
    for _ in range(30):
        await asyncio.sleep(0.1)
        await hass.async_block_till_done()
        if hass.states.get(ent).attributes.get("schedule"):
            break
    assert hass.states.get(ent).attributes["schedule"]["mon"] == ["06:00-08:00", "16:00-22:30"]

    resp = await hass.services.async_call(
        DOMAIN, "get_schedule", {ATTR_ENTITY_ID: ent}, blocking=True, return_response=True
    )
    assert resp[ent]["schedule"]["sat"] == ["07:00-22:30"]

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "set_schedule",
            {ATTR_ENTITY_ID: ent, "schedule": {"mon": ["06:00-09:00", "08:00-10:00"]}},
            blocking=True,
        )

    await hass.services.async_call(
        DOMAIN,
        "set_schedule",
        {ATTR_ENTITY_ID: ent, "schedule": {"mon": ["05:00-07:30"], "sun": ["08:00-20:00"]}},
        blocking=True,
    )
    for _ in range(30):
        await asyncio.sleep(0.1)
        await hass.async_block_till_done()
        if hass.states.get(ent).attributes["schedule"]["mon"] == ["05:00-07:30"]:
            break
    sched = hass.states.get(ent).attributes["schedule"]
    assert sched["mon"] == ["05:00-07:30"] and sched["sun"] == ["08:00-20:00"] and sched["tue"] == []


async def test_config_flow_existing_key(hass: HomeAssistant, fake: FakeGrid):
    from custom_components.devismart.const import CONF_PEER_ID

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "manual"})
    assert result["step_id"] == "manual"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_PRIVATE_KEY: "zz", CONF_PEER_ID: fake.device_pk.hex(), "name": "Bath", CONF_HOUSE_NAME: ""},
    )
    assert result["errors"] == {"base": "invalid_key"}
    key = crypto.create_private_key().hex()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PRIVATE_KEY: key, CONF_PEER_ID: "00" * 32, "name": "Bath", CONF_HOUSE_NAME: ""}
    )
    assert result["errors"] == {"base": "cannot_connect_device"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PRIVATE_KEY: key.upper(),
            CONF_PEER_ID: fake.device_pk.hex(),
            "name": "Bath",
            CONF_HOUSE_NAME: "Wichrowa",
        },
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["title"] == "Wichrowa"
    assert result["data"][CONF_PRIVATE_KEY] == key
    assert hass.states.get(_devireg_entity_id(hass, fake, CLIMATE_DOMAIN, "climate")) is not None


async def test_presets_home_away_and_boost(hass: HomeAssistant, fake: FakeGrid):
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    await _setup(hass, fake)
    ent = _devireg_entity_id(hass, fake, CLIMATE_DOMAIN, "climate")

    async def settle(pred, n=30):
        for _ in range(n):
            await asyncio.sleep(0.1)
            await hass.async_block_till_done()
            if pred(hass.states.get(ent)):
                return
        raise AssertionError(hass.states.get(ent).attributes)

    await hass.services.async_call(
        CLIMATE_DOMAIN, SERVICE_SET_PRESET_MODE, {ATTR_ENTITY_ID: ent, ATTR_PRESET_MODE: "away"}, blocking=True
    )
    await settle(lambda st: st.attributes["preset_mode"] == "away" and st.attributes["temperature"] == 19.0)

    await hass.services.async_call(
        CLIMATE_DOMAIN, SERVICE_SET_PRESET_MODE, {ATTR_ENTITY_ID: ent, ATTR_PRESET_MODE: "home"}, blocking=True
    )
    await settle(lambda st: st.attributes["preset_mode"] == "home" and st.attributes["temperature"] == 25.0)

    await hass.services.async_call(
        CLIMATE_DOMAIN, SERVICE_SET_PRESET_MODE, {ATTR_ENTITY_ID: ent, ATTR_PRESET_MODE: "schedule"}, blocking=True
    )
    await settle(lambda st: st.attributes["preset_mode"] == "schedule")

    await hass.services.async_call(
        DOMAIN, "boost", {ATTR_ENTITY_ID: ent, "temperature": 27, "duration": {"minutes": 30}}, blocking=True
    )
    await settle(lambda st: st.attributes["preset_mode"] == "manual" and st.attributes["temperature"] == 27.0)
    assert hass.states.get(ent).attributes["boost_until"] is not None

    async_fire_time_changed(hass, dt_util.utcnow() + __import__("datetime").timedelta(minutes=31))
    await settle(lambda st: st.attributes["preset_mode"] == "schedule" and st.attributes["boost_until"] is None, n=60)
    # manual setpoint restored to its pre-boost value
    assert hass.states.get(_devireg_entity_id(hass, fake, "number", "setpoint_manual")).state == "19.0"
