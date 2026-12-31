"""Set up binary sensors for the entry's device type."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .runtime import HeatingConfigEntry


async def async_setup_entry(hass: HomeAssistant, entry: HeatingConfigEntry, add: AddEntitiesCallback) -> None:
    entry.runtime_data.setup_binary_sensors(add)
