"""Climate entity."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ATTR_TEMPERATURE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import PRECISION_TENTHS, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DeviSmartConfigEntry
from .const import (
    PRESET_FROST,
    PRESET_MANUAL,
    PRESET_OVERRIDE,
    PRESET_SCHEDULE,
    PRESET_VACATION,
)
from .coordinator import DeviSmartCoordinator
from .entity import DeviSmartEntity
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

_PRESET_TO_MODE = {
    PRESET_SCHEDULE: MODE_SCHEDULE,
    PRESET_MANUAL: MODE_MANUAL,
    PRESET_OVERRIDE: MODE_OVERRIDE,
    PRESET_VACATION: MODE_VACATION,
    PRESET_FROST: MODE_PAUSE,
}
_MODE_TO_PRESET = {v: k for k, v in _PRESET_TO_MODE.items()}


async def async_setup_entry(
    hass: HomeAssistant, entry: DeviSmartConfigEntry, add: AddEntitiesCallback
) -> None:
    add(DeviSmartClimate(c) for c in entry.runtime_data.coordinators)


class DeviSmartClimate(DeviSmartEntity, ClimateEntity):
    _attr_name = None
    _attr_translation_key = "thermostat"
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_precision = PRECISION_TENTHS
    _attr_target_temperature_step = 0.5
    _attr_min_temp = MIN_TEMP
    _attr_max_temp = MAX_TEMP
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
    _attr_preset_modes = list(_PRESET_TO_MODE)
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator: DeviSmartCoordinator) -> None:
        super().__init__(coordinator, "climate")
        self._last_heat_mode = MODE_SCHEDULE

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
        return _MODE_TO_PRESET.get(self.state_data.mode or "")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        s = self.state_data
        return {
            "floor_temperature": s.temperature_floor,
            "room_temperature": s.temperature_room,
            "control_state": s.control_state_name,
            "active_setpoint": s.active_setpoint_attr,
            "regulation": {0: "room", 1: "floor", 2: "room_and_floor"}.get(
                s.regulation_type
            ),
        }

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temp = kwargs.get(ATTR_TEMPERATURE)
        if temp is None:
            return
        if self.state_data.mode == MODE_OFF:
            # Setting a temperature while off: switch to manual so the value is meaningful.
            await self._run(self.coordinator.device.set_mode(MODE_MANUAL))
            await self._run(
                self.coordinator.device.set_setpoint("setpoint_manual", float(temp))
            )
            return
        await self._run(self.coordinator.device.set_target_temperature(float(temp)))

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            await self._run(self.coordinator.device.set_mode(MODE_OFF))
        else:
            await self._run(self.coordinator.device.set_mode(self._last_heat_mode))

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self._run(self.coordinator.device.set_mode(_PRESET_TO_MODE[preset_mode]))

    async def async_turn_on(self) -> None:
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)
