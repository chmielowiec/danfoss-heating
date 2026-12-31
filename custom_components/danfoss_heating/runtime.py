"""Shared entry lifecycle and device-specific Home Assistant behavior."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import asdict
from functools import partial
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from pydanfoss_heating.icon import PRESETS, IconController
from pydanfoss_heating.manager import GridManager

from .const import CONF_PEER_ID, CONF_PRIVATE_KEY, CONF_ROOMS, PLATFORMS, ROOM_NAME, ROOM_PEER_ID
from .coordinator import DeviSmartCoordinator
from .devireg_binary_sensor import async_add_devismart_binary_sensors
from .devireg_climate import async_add_devismart_climate
from .devireg_number import async_add_devismart_numbers
from .devireg_sensor import async_add_devismart_sensors
from .icon_binary_sensor import IconControllerConnectivity, IconHeatingSensor, IconRoomCommunicationProblem
from .icon_climate import IconClimate
from .icon_entity import async_add_icon_rooms, async_register_icon_controller
from .icon_number import IconSetpointNumber
from .icon_sensor import IconOutputDutyCycle

type HeatingConfigEntry = ConfigEntry[HeatingRuntime]


class HeatingRuntime(ABC):
    platforms: list[Platform]

    def __init__(self, hass: HomeAssistant, entry: HeatingConfigEntry) -> None:
        self.entry = entry
        self.manager = GridManager(bytes.fromhex(entry.data[CONF_PRIVATE_KEY]))

    @abstractmethod
    async def async_start(self) -> None: ...

    @abstractmethod
    async def async_stop(self) -> None: ...

    @abstractmethod
    def setup_climate(self, add: AddEntitiesCallback) -> None: ...

    @abstractmethod
    def setup_binary_sensors(self, add: AddEntitiesCallback) -> None: ...

    @abstractmethod
    def setup_numbers(self, add: AddEntitiesCallback) -> None: ...

    @abstractmethod
    def setup_sensors(self, add: AddEntitiesCallback) -> None: ...

    @abstractmethod
    def diagnostic_devices(self) -> list[dict[str, Any]]: ...

    async def async_close(self) -> None:
        try:
            await self.async_stop()
        finally:
            await self.manager.close()


class DeviRegRuntime(HeatingRuntime):
    platforms = PLATFORMS

    def __init__(self, hass: HomeAssistant, entry: HeatingConfigEntry) -> None:
        super().__init__(hass, entry)
        self.coordinators = [
            DeviSmartCoordinator(hass, entry, self.manager, room[ROOM_NAME], bytes.fromhex(room[ROOM_PEER_ID]))
            for room in entry.data[CONF_ROOMS]
        ]

    async def async_start(self) -> None:
        try:
            await self.manager.grid()
        except Exception as exc:
            raise ConfigEntryNotReady(f"Cannot reach the Danfoss grid: {exc}") from exc

        for coordinator in self.coordinators:
            await coordinator.async_start()

        # A silent thermostat should not prevent the others from loading.
        if self.coordinators:
            await asyncio.wait(
                [asyncio.create_task(coordinator.device.wait_for_state(15)) for coordinator in self.coordinators],
                timeout=15,
            )

    async def async_stop(self) -> None:
        for coordinator in self.coordinators:
            await coordinator.async_stop()

    def setup_climate(self, add: AddEntitiesCallback) -> None:
        async_add_devismart_climate(self.coordinators, add)

    def setup_binary_sensors(self, add: AddEntitiesCallback) -> None:
        async_add_devismart_binary_sensors(self.coordinators, add)

    def setup_numbers(self, add: AddEntitiesCallback) -> None:
        async_add_devismart_numbers(self.coordinators, add)

    def setup_sensors(self, add: AddEntitiesCallback) -> None:
        async_add_devismart_sensors(self.coordinators, add)

    def diagnostic_devices(self) -> list[dict[str, Any]]:
        return [
            {
                "room": c.room_name,
                "peer_id": c.peer_id.hex(),
                "last_error": c.device.last_error,
                "state": {
                    key: value if isinstance(value, (int, float, bool, str, type(None))) else str(value)
                    for key, value in asdict(c.data).items()
                },
            }
            for c in self.coordinators
        ]


class IconRuntime(HeatingRuntime):
    platforms = [Platform.CLIMATE, Platform.BINARY_SENSOR, Platform.NUMBER, Platform.SENSOR]

    def __init__(self, hass: HomeAssistant, entry: HeatingConfigEntry) -> None:
        super().__init__(hass, entry)
        self.hass = hass
        self.icon = IconController(self.manager, bytes.fromhex(entry.data[CONF_PEER_ID]))

    async def async_start(self) -> None:
        self.entry.async_on_unload(async_register_icon_controller(self.hass, self.entry.entry_id, self.icon))
        self.icon.start()

    async def async_stop(self) -> None:
        await self.icon.stop()

    def setup_climate(self, add: AddEntitiesCallback) -> None:
        self.entry.async_on_unload(async_add_icon_rooms(self.icon, add, IconClimate))

    def setup_binary_sensors(self, add: AddEntitiesCallback) -> None:
        add([IconControllerConnectivity(self.icon)])
        self.entry.async_on_unload(
            async_add_icon_rooms(self.icon, add, IconHeatingSensor, IconRoomCommunicationProblem)
        )

    def setup_numbers(self, add: AddEntitiesCallback) -> None:
        factories = (partial(IconSetpointNumber, preset=preset) for preset in PRESETS)
        self.entry.async_on_unload(async_add_icon_rooms(self.icon, add, *factories))

    def setup_sensors(self, add: AddEntitiesCallback) -> None:
        self.entry.async_on_unload(async_add_icon_rooms(self.icon, add, IconOutputDutyCycle))

    def diagnostic_devices(self) -> list[dict[str, Any]]:
        return [asdict(room) for room in self.icon.rooms.values()]
