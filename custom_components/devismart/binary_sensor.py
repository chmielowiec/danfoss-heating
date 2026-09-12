"""Binary sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DeviSmartConfigEntry
from .entity import DeviSmartEntity
from .pydevismart.device import DeviceState
from .pydevismart.dominion import Alarm


@dataclass(frozen=True, kw_only=True)
class DeviBinaryDescription(BinarySensorEntityDescription):
    value: Callable[[DeviceState], bool | None]


BINARY_SENSORS: tuple[DeviBinaryDescription, ...] = (
    DeviBinaryDescription(
        key="heating",
        translation_key="heating",
        device_class=BinarySensorDeviceClass.HEAT,
        value=lambda s: s.heating,
    ),
    DeviBinaryDescription(
        key="window_open",
        translation_key="window_open",
        device_class=BinarySensorDeviceClass.WINDOW,
        value=lambda s: s.window_open,
    ),
    DeviBinaryDescription(
        key="cloud_connected",
        translation_key="cloud_connected",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda s: s.cloud_connected,
    ),
    DeviBinaryDescription(
        key="floor_sensor_connected",
        translation_key="floor_sensor_connected",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value=lambda s: s.floor_sensor_connected,
    ),
    DeviBinaryDescription(
        key="alarm_disconnected",
        translation_key="alarm_disconnected",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda s: s.alarm_active(Alarm.DISCONNECTED),
    ),
    DeviBinaryDescription(
        key="alarm_short_circuited",
        translation_key="alarm_short_circuited",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda s: s.alarm_active(Alarm.SHORT_CIRCUITED),
    ),
    DeviBinaryDescription(
        key="alarm_overheat",
        translation_key="alarm_overheat",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda s: s.alarm_active(Alarm.OVERHEAT),
    ),
    DeviBinaryDescription(
        key="alarm_unrecoverable",
        translation_key="alarm_unrecoverable",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda s: s.alarm_active(Alarm.UNRECOVERABLE),
    ),
    DeviBinaryDescription(
        key="breakout",
        translation_key="breakout",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value=lambda s: s.breakout,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: DeviSmartConfigEntry, add: AddEntitiesCallback
) -> None:
    add(
        DeviSmartBinarySensor(c, d)
        for c in entry.runtime_data.coordinators
        for d in BINARY_SENSORS
    )


class DeviSmartBinarySensor(DeviSmartEntity, BinarySensorEntity):
    entity_description: DeviBinaryDescription

    def __init__(self, coordinator, description: DeviBinaryDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value(self.state_data)
