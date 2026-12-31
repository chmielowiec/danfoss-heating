"""Push-based coordinator wrapping one DeviSmartDevice."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from pydanfoss_heating.device import DeviceState, DeviSmartDevice
from pydanfoss_heating.manager import GridManager

from .const import DOMAIN, MANUFACTURER, MODEL

_LOGGER = logging.getLogger(__name__)


class DeviSmartCoordinator(DataUpdateCoordinator[DeviceState]):
    """Holds the live DeviceState; updates are pushed by the device task."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        manager: GridManager,
        name: str,
        peer_id: bytes,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN} {name}",
            config_entry=entry,
            update_interval=None,
        )
        self.room_name = name
        self.peer_id = peer_id
        self.device = DeviSmartDevice(manager.grid, peer_id, name=name)
        self.data = self.device.state
        self._unsub = self.device.add_listener(self._on_device_update)

    @callback
    def _on_device_update(self, device: DeviSmartDevice) -> None:
        self.async_set_updated_data(device.state)

    async def async_start(self) -> None:
        await self.device.start()

    async def async_stop(self) -> None:
        self._unsub()
        await self.device.stop()

    @property
    def available(self) -> bool:
        return self.data.connected

    @property
    def device_info(self) -> DeviceInfo:
        s = self.data
        return DeviceInfo(
            identifiers={(DOMAIN, self.peer_id.hex())},
            manufacturer=MANUFACTURER,
            model=MODEL,
            name=s.room_name or self.room_name,
            serial_number=str(s.serial_number) if s.serial_number else None,
            sw_version=s.firmware,
            hw_version=s.hardware,
            suggested_area=s.room_name or self.room_name,
        )
