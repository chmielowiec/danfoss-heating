"""Discovery, room identity, and updates shared by Icon entities."""

from collections.abc import Callable

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from pydanfoss_heating.icon import IconController, IconRoom

from .const import DOMAIN


def icon_controller_identifier(icon: IconController) -> tuple[str, str]:
    return DOMAIN, f"icon_{icon.peer_id.hex()}"


@callback
def async_register_icon_controller(hass: HomeAssistant, entry_id: str, icon: IconController) -> Callable[[], None]:
    registry = dr.async_get(hass)
    device_id = registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={icon_controller_identifier(icon)},
        manufacturer="Danfoss",
        model="Icon controller",
        name="Danfoss Icon Controller",
    ).id

    @callback
    def update_versions() -> None:
        device = registry.async_get(device_id)
        if device is None:
            return
        software = icon.firmware or device.sw_version
        hardware = icon.hardware or device.hw_version
        if (software, hardware) != (device.sw_version, device.hw_version):
            registry.async_update_device(device_id, sw_version=software, hw_version=hardware)

    return icon.subscribe(update_versions)


@callback
def async_add_icon_rooms(
    icon: IconController, add: AddEntitiesCallback, *factories: Callable[[IconController, int], Entity]
) -> Callable[[], None]:
    known: set[int] = set()

    @callback
    def discover() -> None:
        numbers = sorted(icon.rooms.keys() - known)
        if numbers:
            known.update(numbers)
            add([make_entity(icon, number) for number in numbers for make_entity in factories])

    discover()
    return icon.subscribe(discover)


class IconRoomEntity(Entity):
    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, icon: IconController, number: int, entity_key: str | None = None) -> None:
        self._icon = icon
        self._number = number
        room_id = f"icon_{icon.peer_id.hex()}_{number}"
        self._attr_unique_id = f"{room_id}_{entity_key}" if entity_key else room_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, room_id)},
            manufacturer="Danfoss",
            model="Icon room",
            name=self._room.name,
        )

    @property
    def _room(self) -> IconRoom:
        return self._icon.rooms[self._number]

    @property
    def available(self) -> bool:
        return self._icon.available

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._icon.subscribe(self.async_write_ha_state))
        device = self.device_entry
        entry_id = self.registry_entry.config_entry_id if self.registry_entry else None
        if device is None or entry_id is None:
            return
        registry = dr.async_get(self.hass)
        identifier = icon_controller_identifier(self._icon)
        for controller in dr.async_entries_for_config_entry(registry, entry_id):
            if identifier in controller.identifiers:
                registry.async_update_device(device.id, via_device_id=controller.id)
                break
