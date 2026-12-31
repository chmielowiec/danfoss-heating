"""Danfoss Icon room heating indicator."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity

from .icon_entity import IconRoomEntity
from .pydevismart.icon import IconController


class IconHeatingSensor(IconRoomEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _attr_translation_key = "heating"

    def __init__(self, icon: IconController, number: int) -> None:
        super().__init__(icon, number, "heating")

    @property
    def is_on(self) -> bool | None:
        action = self._room.action
        return action == "heating" if action is not None else None
