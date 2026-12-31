"""Home Assistant climate entities for rooms on an Icon controller."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACAction, HVACMode
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .pydevismart.errors import DeviSmartError
from .pydevismart.icon import MAX_TEMPERATURE, MIN_TEMPERATURE, PRESETS, IconController, IconRoom


@callback
def async_add_icon_rooms(icon: IconController, add: AddEntitiesCallback) -> Callable[[], None]:
    known: set[int] = set()

    @callback
    def discover() -> None:
        numbers = sorted(icon.rooms.keys() - known)
        if numbers:
            known.update(numbers)
            add([IconClimate(icon, number) for number in numbers])

    discover()
    return icon.subscribe(discover)


class IconClimate(ClimateEntity):
    _attr_should_poll = False
    _attr_has_entity_name = True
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
        self._icon = icon
        self._number = number
        self._attr_unique_id = f"icon_{icon.peer_id.hex()}_{number}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._attr_unique_id)},
            manufacturer="Danfoss",
            model="Icon room",
            name=self._room.name,
        )

    @property
    def _room(self) -> IconRoom:
        return self._icon.rooms[self._number]

    @property
    def available(self) -> bool:
        return self._icon.available and self._room.current_temperature is not None

    @property
    def current_temperature(self) -> float | None:
        return self._room.current_temperature

    @property
    def target_temperature(self) -> float | None:
        return self._room.target_temperature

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

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._icon.subscribe(self.async_write_ha_state))

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode != self.hvac_mode:
            raise HomeAssistantError("Change heating/cooling at the Icon controller")

    async def async_set_temperature(self, **kwargs: Any) -> None:
        try:
            await self._icon.set_temperature(self._number, kwargs[ATTR_TEMPERATURE])
        except (DeviSmartError, OSError, ValueError) as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        try:
            await self._icon.set_preset(self._number, preset_mode)
        except (DeviSmartError, OSError, ValueError) as exc:
            raise HomeAssistantError(str(exc)) from exc
