"""Danfoss Icon room heating and communication diagnostics."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory

from .icon_entity import IconRoomEntity
from .pydevismart.icon import ROOM_COMMUNICATION_LOST, IconController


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
