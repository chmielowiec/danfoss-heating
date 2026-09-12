"""Setpoint and brightness numbers."""

from __future__ import annotations

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DeviSmartConfigEntry
from .entity import DeviSmartEntity
from .pydevismart.device import MAX_TEMP, MIN_TEMP


def _temp(key: str, **kw) -> NumberEntityDescription:
    return NumberEntityDescription(
        key=key,
        translation_key=key,
        device_class=NumberDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        native_min_value=MIN_TEMP,
        native_max_value=MAX_TEMP,
        native_step=0.5,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        **kw,
    )


NUMBERS = (
    _temp("setpoint_comfort"),
    _temp("setpoint_economy"),
    _temp("setpoint_manual"),
    _temp("setpoint_away"),
    _temp("setpoint_frost_protection"),
    _temp("setpoint_min_floor"),
    _temp("setpoint_max_floor"),
    NumberEntityDescription(
        key="brightness",
        translation_key="brightness",
        native_unit_of_measurement=PERCENTAGE,
        native_min_value=10,
        native_max_value=100,
        native_step=1,
        mode=NumberMode.SLIDER,
        entity_category=EntityCategory.CONFIG,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: DeviSmartConfigEntry, add: AddEntitiesCallback
) -> None:
    add(DeviSmartNumber(c, d) for c in entry.runtime_data.coordinators for d in NUMBERS)


class DeviSmartNumber(DeviSmartEntity, NumberEntity):
    def __init__(self, coordinator, description: NumberEntityDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | None:
        return getattr(self.state_data, self.entity_description.key)

    async def async_set_native_value(self, value: float) -> None:
        key = self.entity_description.key
        if key == "brightness":
            await self._run(self.coordinator.device.set_brightness(int(value)))
        else:
            await self._run(self.coordinator.device.set_setpoint(key, value))
