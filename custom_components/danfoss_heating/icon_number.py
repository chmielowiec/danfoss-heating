"""Editable Icon room preset temperatures."""

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.exceptions import HomeAssistantError

from pydanfoss_heating.errors import DeviSmartError
from pydanfoss_heating.icon import MAX_TEMPERATURE, MIN_TEMPERATURE, IconController

from .icon_entity import IconRoomEntity


class IconSetpointNumber(IconRoomEntity, NumberEntity):
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_min_value = MIN_TEMPERATURE
    _attr_native_max_value = MAX_TEMPERATURE
    _attr_native_step = 0.5
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, icon: IconController, number: int, *, preset: str) -> None:
        super().__init__(icon, number, f"setpoint_{preset}")
        self._preset = preset
        self._attr_translation_key = f"icon_setpoint_{preset}"

    @property
    def native_value(self) -> float | None:
        return self._room.setpoints.get(self._preset)

    async def async_set_native_value(self, value: float) -> None:
        try:
            await self._icon.set_temperature(self._number, value, preset=self._preset)
        except (DeviSmartError, OSError, ValueError) as exc:
            raise HomeAssistantError(str(exc)) from exc
