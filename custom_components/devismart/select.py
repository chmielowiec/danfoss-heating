"""Control mode select (mirrors the DEVI app's mode picker)."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DeviSmartConfigEntry
from .entity import DeviSmartEntity
from .pydevismart.device import MODES


async def async_setup_entry(
    hass: HomeAssistant, entry: DeviSmartConfigEntry, add: AddEntitiesCallback
) -> None:
    add(DeviSmartModeSelect(c) for c in entry.runtime_data.coordinators)


class DeviSmartModeSelect(DeviSmartEntity, SelectEntity):
    _attr_translation_key = "mode"
    _attr_options = list(MODES)

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "mode")

    @property
    def current_option(self) -> str | None:
        return self.state_data.mode

    async def async_select_option(self, option: str) -> None:
        await self._run(self.coordinator.device.set_mode(option))
