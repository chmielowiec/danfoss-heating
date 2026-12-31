"""Base entity."""

from __future__ import annotations

from homeassistant.helpers.update_coordinator import CoordinatorEntity

from pydanfoss_heating.device import DeviceState

from .coordinator import DeviSmartCoordinator


class DeviSmartEntity(CoordinatorEntity[DeviSmartCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: DeviSmartCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._key = key
        self._attr_unique_id = f"{coordinator.peer_id.hex()}_{key}"
        self._attr_device_info = coordinator.device_info

    @property
    def state_data(self) -> DeviceState:
        return self.coordinator.data

    @property
    def available(self) -> bool:
        return super().available and self.state_data.connected

    async def _run(self, coro) -> None:
        """Execute a device command, mapping library errors to HA errors."""
        from homeassistant.exceptions import HomeAssistantError

        from pydanfoss_heating.errors import DeviSmartError

        try:
            await coro
        except (DeviSmartError, ValueError) as exc:
            raise HomeAssistantError(f"{self.coordinator.room_name}: {exc}") from exc
