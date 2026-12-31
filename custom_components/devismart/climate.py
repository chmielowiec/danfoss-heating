"""Climate entity."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.components.climate import (
    ATTR_TEMPERATURE,
    PRESET_AWAY,
    PRESET_HOME,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import PRECISION_TENTHS, UnitOfTemperature
from homeassistant.core import HomeAssistant, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from . import DeviSmartConfigEntry
from .const import (
    PRESET_FROST,
    PRESET_MANUAL,
    PRESET_SCHEDULE,
    PRESET_VACATION,
    SERVICE_BOOST,
    SERVICE_CANCEL_BOOST,
    SERVICE_GET_SCHEDULE,
    SERVICE_SET_SCHEDULE,
)
from .coordinator import DeviSmartCoordinator
from .entity import DeviSmartEntity
from .icon_climate import async_add_icon_rooms
from .pydevismart.device import (
    MAX_TEMP,
    MIN_TEMP,
    MODE_MANUAL,
    MODE_OFF,
    MODE_OVERRIDE,
    MODE_PAUSE,
    MODE_SCHEDULE,
    MODE_VACATION,
)
from .pydevismart.schedule import DAYS, WeekSchedule

_LOGGER = logging.getLogger(__name__)

_PRESET_TO_MODE = {
    PRESET_SCHEDULE: MODE_SCHEDULE,
    PRESET_MANUAL: MODE_MANUAL,
    PRESET_HOME: MODE_OVERRIDE,
    PRESET_VACATION: MODE_VACATION,
    PRESET_FROST: MODE_PAUSE,
}
_MODE_TO_PRESET = {v: k for k, v in _PRESET_TO_MODE.items()}
# HA-standard presets, mapped onto what the thermostat can actually do:
#   home  -> temporary "at home" override (comfort setpoint until the next scheduled change)
#   away  -> manual mode at the economy setpoint (stays until another preset is chosen)
PRESETS = [*_PRESET_TO_MODE, PRESET_AWAY]


SCHEDULE_SCHEMA = {vol.Optional(day): vol.All(cv.ensure_list, [cv.string]) for day in DAYS}


async def async_setup_entry(hass: HomeAssistant, entry: DeviSmartConfigEntry, add: AddEntitiesCallback) -> None:
    if (icon := entry.runtime_data.icon) is not None:
        entry.async_on_unload(async_add_icon_rooms(icon, add))
        return
    add(DeviSmartClimate(c) for c in entry.runtime_data.coordinators)
    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_SET_SCHEDULE,
        {vol.Required("schedule"): vol.Schema(SCHEDULE_SCHEMA)},
        "async_set_schedule",
    )
    platform.async_register_entity_service(
        SERVICE_BOOST,
        {
            vol.Required("temperature"): vol.All(vol.Coerce(float), vol.Range(min=MIN_TEMP, max=MAX_TEMP)),
            vol.Required("duration"): cv.positive_time_period,
        },
        "async_boost",
    )
    platform.async_register_entity_service(SERVICE_CANCEL_BOOST, None, "async_cancel_boost")
    platform.async_register_entity_service(
        SERVICE_GET_SCHEDULE,
        None,
        "async_get_schedule",
        supports_response=SupportsResponse.ONLY,
    )


class DeviSmartClimate(DeviSmartEntity, ClimateEntity):
    _attr_name = None
    _attr_translation_key = "thermostat"
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_precision = PRECISION_TENTHS
    _attr_target_temperature_step = 0.5
    _attr_min_temp = MIN_TEMP
    _attr_max_temp = MAX_TEMP
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
    _attr_preset_modes = PRESETS
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator: DeviSmartCoordinator) -> None:
        super().__init__(coordinator, "climate")
        self._last_heat_mode = MODE_SCHEDULE
        self._boost_cancel = None
        self._boost_restore: tuple[str, float | None] | None = None
        self._boost_until = None

    @property
    def current_temperature(self) -> float | None:
        return self.state_data.current_temperature

    @property
    def target_temperature(self) -> float | None:
        return self.state_data.target_temperature

    @property
    def hvac_mode(self) -> HVACMode | None:
        mode = self.state_data.mode
        if mode is None:
            return None
        if mode != MODE_OFF:
            self._last_heat_mode = mode
        return HVACMode.OFF if mode == MODE_OFF else HVACMode.HEAT

    @property
    def hvac_action(self) -> HVACAction | None:
        s = self.state_data
        if s.mode == MODE_OFF:
            return HVACAction.OFF
        if s.heating is None:
            return None
        return HVACAction.HEATING if s.heating else HVACAction.IDLE

    @property
    def preset_mode(self) -> str | None:
        s = self.state_data
        if s.mode == MODE_MANUAL and s.setpoint_manual is not None and s.setpoint_manual == s.setpoint_economy:
            return PRESET_AWAY
        return _MODE_TO_PRESET.get(s.mode or "")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        s = self.state_data
        return {
            "floor_temperature": s.temperature_floor,
            "room_temperature": s.temperature_room,
            "control_state": s.control_state_name,
            "active_setpoint": s.active_setpoint_attr,
            "regulation": {0: "room", 1: "floor", 2: "room_and_floor"}.get(s.regulation_type),
            "schedule": s.schedule.to_dict() if s.schedule else None,
            "boost_until": self._boost_until.isoformat() if self._boost_until else None,
        }

    async def async_set_schedule(self, schedule: dict[str, list[str]]) -> None:
        """Replace the weekly at-home schedule. Days not given become economy all day."""
        try:
            ws = WeekSchedule.from_dict(schedule)
        except ValueError as exc:
            raise ServiceValidationError(str(exc)) from exc
        await self._run(self.coordinator.device.set_schedule(ws))

    async def async_get_schedule(self) -> ServiceResponse:
        s = self.state_data.schedule
        return {"schedule": s.to_dict() if s else None}

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temp = kwargs.get(ATTR_TEMPERATURE)
        if temp is None:
            return
        if self.state_data.mode == MODE_OFF:
            # Setting a temperature while off: switch to manual so the value is meaningful.
            await self._run(self.coordinator.device.set_mode(MODE_MANUAL))
            await self._run(self.coordinator.device.set_setpoint("setpoint_manual", float(temp)))
            return
        await self._run(self.coordinator.device.set_target_temperature(float(temp)))

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            await self._run(self.coordinator.device.set_mode(MODE_OFF))
        else:
            await self._run(self.coordinator.device.set_mode(self._last_heat_mode))

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        dev = self.coordinator.device
        if preset_mode == PRESET_AWAY:
            eco = self.state_data.setpoint_economy
            if eco is None:
                raise HomeAssistantError("economy setpoint not known yet")
            await self._run(dev.set_manual(eco))
        else:
            await self._run(dev.set_mode(_PRESET_TO_MODE[preset_mode]))

    # ------------------------------------------------------------- boost
    async def async_boost(self, temperature: float, duration) -> None:
        """Heat to `temperature` in manual mode for `duration`, then restore the previous mode."""
        s = self.state_data
        if self._boost_restore is None:  # do not overwrite the pre-boost state on re-boost
            self._boost_restore = (s.mode or MODE_SCHEDULE, s.setpoint_manual)
        await self._run(self.coordinator.device.set_manual(float(temperature)))
        if self._boost_cancel:
            self._boost_cancel()
        self._boost_until = dt_util.utcnow() + duration
        self._boost_cancel = async_call_later(self.hass, duration.total_seconds(), self._async_boost_expired)
        self.async_write_ha_state()

    async def _async_boost_expired(self, _now) -> None:
        self._boost_cancel = None
        await self._restore_after_boost()

    async def async_cancel_boost(self) -> None:
        if self._boost_cancel:
            self._boost_cancel()
            self._boost_cancel = None
        await self._restore_after_boost()

    async def _restore_after_boost(self) -> None:
        restore, self._boost_restore = self._boost_restore, None
        self._boost_until = None
        if restore is None:
            self.async_write_ha_state()
            return
        mode, manual_setpoint = restore
        dev = self.coordinator.device
        try:
            if manual_setpoint is not None:
                await dev.set_setpoint("setpoint_manual", manual_setpoint)
            if mode != MODE_MANUAL:
                await dev.set_mode(mode)
        except Exception as exc:  # noqa: BLE001 - the device may be offline; state resyncs on reconnect
            _LOGGER.warning("%s: could not restore mode after boost: %s", self.coordinator.room_name, exc)
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._boost_cancel:
            self._boost_cancel()
            self._boost_cancel = None
        await super().async_will_remove_from_hass()

    async def async_turn_on(self) -> None:
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)
