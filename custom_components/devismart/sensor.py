"""Sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfEnergy,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DeviSmartConfigEntry
from .entity import DeviSmartEntity
from .pydevismart.device import DeviceState
from .pydevismart.dominion import ControlState


@dataclass(frozen=True, kw_only=True)
class DeviSensorDescription(SensorEntityDescription):
    value: Callable[[DeviceState], object]
    enabled: Callable[[DeviceState], bool] = lambda s: True


SENSORS: tuple[DeviSensorDescription, ...] = (
    DeviSensorDescription(
        key="temperature_floor",
        translation_key="temperature_floor",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        value=lambda s: s.temperature_floor,
    ),
    DeviSensorDescription(
        key="temperature_room",
        translation_key="temperature_room",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        value=lambda s: s.temperature_room,
    ),
    DeviSensorDescription(
        key="control_state",
        translation_key="control_state",
        device_class=SensorDeviceClass.ENUM,
        options=[c.name.lower() for c in ControlState],
        value=lambda s: (
            s.control_state_name
            if s.control_state in ControlState._value2member_map_
            else None
        ),
    ),
    DeviSensorDescription(
        key="energy_7d",
        translation_key="energy_7d",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value=lambda s: s.energy_kwh(s.relay_on_time_7d_s),
        enabled=lambda s: bool(s.output_power_w),
    ),
    DeviSensorDescription(
        key="energy_30d",
        translation_key="energy_30d",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value=lambda s: s.energy_kwh(s.relay_on_time_30d_s),
        enabled=lambda s: bool(s.output_power_w),
    ),
    DeviSensorDescription(
        key="energy_total",
        translation_key="energy_total",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value=lambda s: s.energy_kwh(s.relay_on_time_total_s),
        enabled=lambda s: bool(s.output_power_w),
    ),
    DeviSensorDescription(
        key="relay_on_time_total",
        translation_key="relay_on_time_total",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_unit_of_measurement=UnitOfTime.HOURS,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda s: s.relay_on_time_total_s,
    ),
    DeviSensorDescription(
        key="relay_switch_count",
        translation_key="relay_switch_count",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value=lambda s: s.relay_switch_count,
    ),
    DeviSensorDescription(
        key="wifi_strength",
        translation_key="wifi_strength",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value=lambda s: s.wifi_strength_dbm,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: DeviSmartConfigEntry, add: AddEntitiesCallback
) -> None:
    add(
        DeviSmartSensor(c, d)
        for c in entry.runtime_data.coordinators
        for d in SENSORS
        if d.enabled(c.data)
        or not c.data.connected  # keep energy sensors if the dump hasn't arrived yet
    )


class DeviSmartSensor(DeviSmartEntity, SensorEntity):
    entity_description: DeviSensorDescription

    def __init__(self, coordinator, description: DeviSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self):
        return self.entity_description.value(self.state_data)
