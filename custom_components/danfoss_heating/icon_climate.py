"""Home Assistant climate entities for rooms on an Icon controller."""

from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACAction, HVACMode
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.temperature import display_temp

from pydanfoss_heating.errors import DeviSmartError
from pydanfoss_heating.icon import MAX_TEMPERATURE, MIN_TEMPERATURE, PRESETS, IconController

from .icon_entity import IconRoomEntity


class IconClimate(IconRoomEntity, ClimateEntity):
    _attr_name = None
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5
    _attr_min_temp = MIN_TEMPERATURE
    _attr_max_temp = MAX_TEMPERATURE
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.COOL]
    _enable_turn_on_off_backwards_compatibility = False
    _attr_preset_modes = list(PRESETS)
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.PRESET_MODE

    def __init__(self, icon: IconController, number: int) -> None:
        super().__init__(icon, number)
        self._pending_target: tuple[str, float] | None = None
        self._temperature_lock = asyncio.Lock()

    @property
    def available(self) -> bool:
        return super().available and self._room.current_temperature is not None

    @property
    def current_temperature(self) -> float | None:
        return self._room.current_temperature

    @property
    def target_temperature(self) -> float | None:
        if self._pending_target is not None and self._pending_target[0] == self._room.preset:
            return self._pending_target[1]
        return self._room.target_temperature

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "reported_target_temperature": display_temp(
                self.hass, self._room.reported_target, UnitOfTemperature.CELSIUS, self.precision
            ),
        }

    @property
    def hvac_mode(self) -> HVACMode | None:
        mode = self._icon.mode
        return HVACMode(mode) if mode else None

    @property
    def hvac_action(self) -> HVACAction | None:
        return HVACAction(self._room.action) if self._room.action else None

    @property
    def preset_mode(self) -> str | None:
        return self._room.preset

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode != self.hvac_mode:
            raise HomeAssistantError("Change heating/cooling at the Icon controller")

    async def async_set_temperature(self, **kwargs: Any) -> None:
        preset = self._room.preset
        if preset is None:
            raise HomeAssistantError("The room has not reported its active preset")
        temperature = kwargs[ATTR_TEMPERATURE]
        pending = (preset, temperature)
        self._pending_target = pending
        self.async_write_ha_state()
        try:
            async with self._temperature_lock:
                if self._pending_target is pending:
                    await self._icon.set_temperature_confirmed(self._number, temperature, preset=preset)
        except (DeviSmartError, OSError, ValueError) as exc:
            if self._pending_target is pending:
                raise HomeAssistantError(str(exc)) from exc
        finally:
            if self._pending_target is pending:
                self._pending_target = None
                self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        self._pending_target = None
        await super().async_will_remove_from_hass()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        try:
            await self._icon.set_preset(self._number, preset_mode)
        except (DeviSmartError, OSError, ValueError) as exc:
            raise HomeAssistantError(str(exc)) from exc
