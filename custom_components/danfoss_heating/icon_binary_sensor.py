"""Danfoss Icon controller connectivity and room diagnostics."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.helpers.device_registry import DeviceInfo

from pydanfoss_heating.icon import ROOM_COMMUNICATION_LOST, IconController

from .icon_entity import IconRoomEntity, icon_controller_identifier


class IconControllerConnectivity(BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "icon_controller_connectivity"

    def __init__(self, icon: IconController) -> None:
        self._icon = icon
        identifier = icon_controller_identifier(icon)
        self._attr_unique_id = f"{identifier[1]}_connectivity"
        self._attr_device_info = DeviceInfo(identifiers={identifier})

    @property
    def is_on(self) -> bool:
        return self._icon.available

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._icon.subscribe(self.async_write_ha_state))


class IconHeatingSensor(IconRoomEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _attr_translation_key = "heating"

    def __init__(self, icon: IconController, number: int) -> None:
        super().__init__(icon, number, "heating")

    @property
    def is_on(self) -> bool | None:
        action = self._room.action
        return action == "heating" if action is not None else None


class IconRoomCommunicationProblem(IconRoomEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "icon_communication_problem"

    def __init__(self, icon: IconController, number: int) -> None:
        super().__init__(icon, number, "communication_problem")

    @property
    def is_on(self) -> bool | None:
        return {0: False, ROOM_COMMUNICATION_LOST: True}.get(self._room.error_code)
