"""Switches."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DeviSmartConfigEntry
from .entity import DeviSmartEntity

SWITCHES = (
    SwitchEntityDescription(
        key="min_floor_enabled",
        translation_key="min_floor_enabled",
        entity_category=EntityCategory.CONFIG,
    ),
    SwitchEntityDescription(
        key="window_detection",
        translation_key="window_detection",
        entity_category=EntityCategory.CONFIG,
    ),
    SwitchEntityDescription(
        key="forecast",
        translation_key="forecast",
        entity_category=EntityCategory.CONFIG,
    ),
    SwitchEntityDescription(
        key="screen_lock",
        translation_key="screen_lock",
        entity_category=EntityCategory.CONFIG,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: DeviSmartConfigEntry, add: AddEntitiesCallback
) -> None:
    add(
        DeviSmartSwitch(c, d) for c in entry.runtime_data.coordinators for d in SWITCHES
    )


class DeviSmartSwitch(DeviSmartEntity, SwitchEntity):
    def __init__(self, coordinator, description: SwitchEntityDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        return getattr(self.state_data, self.entity_description.key)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._run(
            self.coordinator.device.set_switch(self.entity_description.key, True)
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._run(
            self.coordinator.device.set_switch(self.entity_description.key, False)
        )
