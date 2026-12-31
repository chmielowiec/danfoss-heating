"""Discovery, room identity, and updates shared by Icon entities."""

from collections.abc import Callable

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .pydevismart.icon import IconController, IconRoom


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
