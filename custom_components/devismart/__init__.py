"""DEVIreg Smart thermostats via the Danfoss SecureDeviceGrid (pure Python)."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import CONF_PEER_ID, CONF_PRIVATE_KEY, CONF_ROOMS, PLATFORMS, ROOM_NAME, ROOM_PEER_ID
from .coordinator import DeviSmartCoordinator
from .pydevismart.icon import IconController
from .pydevismart.manager import GridManager

_LOGGER = logging.getLogger(__name__)


@dataclass
class DeviSmartRuntime:
    manager: GridManager
    coordinators: list[DeviSmartCoordinator]
    icon: IconController | None = None


type DeviSmartConfigEntry = ConfigEntry[DeviSmartRuntime]


async def async_setup_entry(hass: HomeAssistant, entry: DeviSmartConfigEntry) -> bool:
    manager = GridManager(bytes.fromhex(entry.data[CONF_PRIVATE_KEY]))
    if entry.data.get("device_type") == "icon":
        icon = IconController(manager, bytes.fromhex(entry.data[CONF_PEER_ID]))
        icon.start()
        entry.runtime_data = DeviSmartRuntime(manager, [], icon)
        try:
            await hass.config_entries.async_forward_entry_setups(entry, [Platform.CLIMATE])
        except (Exception, asyncio.CancelledError):
            await icon.stop()
            await manager.close()
            raise
        return True
    try:
        await manager.grid()
    except Exception as exc:  # noqa: BLE001 - any failure here means "not ready, retry"
        await manager.close()
        raise ConfigEntryNotReady(f"Cannot reach the Danfoss grid: {exc}") from exc

    coordinators = [
        DeviSmartCoordinator(hass, entry, manager, room[ROOM_NAME], bytes.fromhex(room[ROOM_PEER_ID]))
        for room in entry.data[CONF_ROOMS]
    ]
    for c in coordinators:
        await c.async_start()

    # Give the thermostats a moment to send their initial dump so entities start with real values.
    # Not fatal if one is offline: entities simply show unavailable until it comes back.
    await asyncio.wait(
        [asyncio.ensure_future(c.device.wait_for_state(15)) for c in coordinators],
        timeout=15,
    )

    entry.runtime_data = DeviSmartRuntime(manager, coordinators)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: DeviSmartConfigEntry) -> bool:
    if (icon := entry.runtime_data.icon) is not None:
        if not await hass.config_entries.async_unload_platforms(entry, [Platform.CLIMATE]):
            return False
        await icon.stop()
        await entry.runtime_data.manager.close()
        return True
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    for c in entry.runtime_data.coordinators:
        await c.async_stop()
    await entry.runtime_data.manager.close()
    return ok
