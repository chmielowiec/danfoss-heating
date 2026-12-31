"""Optional diagnostic measurements reported by Icon rooms."""

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import PERCENTAGE, EntityCategory

from .icon_entity import IconRoomEntity
from .pydevismart.icon import IconController


class IconOutputDutyCycle(IconRoomEntity, SensorEntity):
    _attr_translation_key = "icon_output_duty_cycle"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, icon: IconController, number: int) -> None:
        super().__init__(icon, number, "output_duty_cycle")

    @property
    def native_value(self) -> float | None:
        return self._room.output_duty_cycle
