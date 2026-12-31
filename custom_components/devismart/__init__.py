"""Danfoss heating devices via the SecureDeviceGrid."""

import asyncio

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .runtime import DeviRegRuntime, HeatingConfigEntry, IconRuntime

type DeviSmartConfigEntry = ConfigEntry[DeviRegRuntime]

_DEVICE_TYPES = {"devireg": DeviRegRuntime, "icon": IconRuntime}


async def async_setup_entry(hass: HomeAssistant, entry: HeatingConfigEntry) -> bool:
    runtime = _DEVICE_TYPES[entry.data.get("device_type", "devireg")](hass, entry)
    entry.runtime_data = runtime
    try:
        await runtime.async_start()
        await hass.config_entries.async_forward_entry_setups(entry, runtime.platforms)
    except (Exception, asyncio.CancelledError):
        await runtime.async_close()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: HeatingConfigEntry) -> bool:
    runtime = entry.runtime_data
    if not await hass.config_entries.async_unload_platforms(entry, runtime.platforms):
        return False
    await runtime.async_close()
    return True
