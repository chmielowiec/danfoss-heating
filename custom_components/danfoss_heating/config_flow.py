"""Configure Danfoss heating using an app sharing code or an existing key."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from pydanfoss_heating import crypto
from pydanfoss_heating.device import DeviSmartDevice
from pydanfoss_heating.discovery import pair_and_fetch_config, pair_and_fetch_icon_config
from pydanfoss_heating.errors import DeviSmartError, GridError, PairingError, PeerRefused
from pydanfoss_heating.icon import IconController
from pydanfoss_heating.manager import GridManager

from .const import (
    CONF_HOUSE_NAME,
    CONF_HOUSE_PEER_ID,
    CONF_OTP,
    CONF_PEER_ID,
    CONF_PRIVATE_KEY,
    CONF_ROOMS,
    CONF_USER_NAME,
    DOMAIN,
    ROOM_NAME,
    ROOM_PEER_ID,
)

_LOGGER = logging.getLogger(__name__)

STEP_PAIR = vol.Schema(
    {
        vol.Required(CONF_USER_NAME, default="Home Assistant"): str,
        vol.Required(CONF_OTP): str,
    }
)
STEP_ICON_PAIR = vol.Schema(
    {
        vol.Required(CONF_USER_NAME, default="Home Assistant"): TextSelector(),
        vol.Required(CONF_OTP): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
    }
)
STEP_MANUAL = vol.Schema(
    {
        vol.Required(CONF_PRIVATE_KEY): str,
        vol.Required(CONF_PEER_ID): str,
        vol.Required("name", default="Thermostat"): str,
        vol.Optional(CONF_HOUSE_NAME, default=""): str,
    }
)
STEP_ICON = vol.Schema(
    {
        vol.Required(CONF_PRIVATE_KEY): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
        vol.Required(CONF_PEER_ID): TextSelector(),
        vol.Optional("name", default="Danfoss Icon"): TextSelector(),
    }
)
_HEX64 = 64


def _hex_key(value: str) -> bytes | None:
    value = value.strip().lower()
    if len(value) != _HEX64:
        return None
    try:
        key = bytes.fromhex(value)
    except ValueError:
        return None
    return key if len(key) == _HEX64 // 2 else None


class DeviSmartConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        # One key per flow: the phone remembers the peer that paired, so keep it stable across retries.
        self._key = crypto.create_private_key()
        self._manager: GridManager | None = None

    async def _manager_get(self) -> GridManager:
        if self._manager is None:
            self._manager = GridManager(self._key)
        return self._manager

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="user", menu_options=["pair", "manual", "icon_pair", "icon_pair_ios", "icon"])

    async def _async_create_icon_entry(self, manager: GridManager, peer: bytes, title: str) -> ConfigFlowResult:
        await self.async_set_unique_id(f"icon_{peer.hex()}")
        self._abort_if_unique_id_configured()
        icon = IconController(manager, peer)
        try:
            icon.start()
            await asyncio.wait_for(icon.ready.wait(), 30)
        finally:
            await icon.stop()
        return self.async_create_entry(
            title=title or "Danfoss Icon",
            data={"device_type": "icon", CONF_PRIVATE_KEY: manager.private_key.hex(), CONF_PEER_ID: peer.hex()},
        )

    async def async_step_icon_pair(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._async_icon_pair(user_input, ios=False)

    async def async_step_icon_pair_ios(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._async_icon_pair(user_input, ios=True)

    async def _async_icon_pair(self, user_input: dict[str, Any] | None, *, ios: bool) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            manager = GridManager(self._key)
            failure = "cannot_connect"
            try:
                grid = await manager.grid()
                failure = "cannot_pair_icon"
                async with asyncio.timeout(60):
                    shared = await pair_and_fetch_icon_config(
                        grid, user_input[CONF_OTP], user_input[CONF_USER_NAME], ios=ios
                    )
                failure = "cannot_connect_paired_icon"
                return await self._async_create_icon_entry(manager, shared.controller_peer_id, shared.house_name)
            except (DeviSmartError, OSError, TimeoutError):
                errors["base"] = failure
            finally:
                await manager.close()
        step_id = "icon_pair_ios" if ios else "icon_pair"
        return self.async_show_form(step_id=step_id, data_schema=STEP_ICON_PAIR, errors=errors)

    async def async_step_icon(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            key = _hex_key(user_input[CONF_PRIVATE_KEY])
            peer = _hex_key(user_input[CONF_PEER_ID])
            if key is None or peer is None:
                errors["base"] = "invalid_key"
            else:
                manager = GridManager(key)
                try:
                    return await self._async_create_icon_entry(manager, peer, user_input.get("name", ""))
                except TimeoutError:
                    errors["base"] = "cannot_connect_icon"
                finally:
                    await manager.close()
        return self.async_show_form(step_id="icon", data_schema=STEP_ICON, errors=errors)

    async def async_step_manual(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Create an entry from an already-paired key (e.g. ha-devi-mqtt's devi_config.json)."""
        errors: dict[str, str] = {}
        if user_input is not None:
            key = _hex_key(user_input[CONF_PRIVATE_KEY])
            peer = _hex_key(user_input[CONF_PEER_ID])
            if key is None or peer is None:
                errors["base"] = "invalid_key"
            else:
                manager = GridManager(key)
                try:
                    await manager.grid()
                    # Prove the key actually reaches this thermostat before creating the entry.
                    dev = DeviSmartDevice(manager.grid, peer, name=user_input["name"])
                    await dev.start()
                    ok = await dev.wait_for_state(20)
                    await dev.stop()
                    if not ok:
                        errors["base"] = "cannot_connect_device"
                except GridError:
                    errors["base"] = "cannot_connect"
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("Unexpected error validating key")
                    errors["base"] = "unknown"
                finally:
                    await manager.close()
            if not errors:
                await self.async_set_unique_id(crypto.public_key(key).hex())
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=user_input[CONF_HOUSE_NAME] or "DEVIreg Smart",
                    data={
                        CONF_PRIVATE_KEY: key.hex(),
                        CONF_USER_NAME: "imported",
                        CONF_HOUSE_NAME: user_input[CONF_HOUSE_NAME],
                        CONF_HOUSE_PEER_ID: None,
                        CONF_ROOMS: [{ROOM_NAME: user_input["name"], ROOM_PEER_ID: peer.hex()}],
                    },
                )
        return self.async_show_form(step_id="manual", data_schema=STEP_MANUAL, errors=errors)

    async def async_step_pair(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                manager = await self._manager_get()
                grid = await manager.grid()
                house = await pair_and_fetch_config(grid, user_input[CONF_OTP], user_input[CONF_USER_NAME])
            except (PairingError, PeerRefused) as exc:
                _LOGGER.debug("Pairing failed: %s", exc)
                errors["base"] = "invalid_otp"
            except GridError as exc:
                _LOGGER.debug("Grid error: %s", exc)
                errors["base"] = "invalid_otp" if "pairing" in str(exc) else "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Unexpected error during pairing")
                errors["base"] = "unknown"
            else:
                await manager.close()
                unique = house.house_peer_id or grid.peer_id_hex
                await self.async_set_unique_id(unique)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=house.house_name or "DEVIreg Smart",
                    data={
                        CONF_PRIVATE_KEY: self._key.hex(),
                        CONF_USER_NAME: user_input[CONF_USER_NAME],
                        CONF_HOUSE_NAME: house.house_name,
                        CONF_HOUSE_PEER_ID: house.house_peer_id,
                        CONF_ROOMS: [{ROOM_NAME: r.name, ROOM_PEER_ID: r.peer_id} for r in house.rooms],
                    },
                )
        return self.async_show_form(step_id="pair", data_schema=STEP_PAIR, errors=errors)

    async def async_step_import(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Import an existing ha-devi-mqtt devi_config.json (privateKey, rooms[].devicePeerID)."""
        rooms = [
            {
                ROOM_NAME: r.get("name") or r.get("roomName") or "Thermostat",
                ROOM_PEER_ID: (r.get("devicePeerID") or r.get("peerId")).lower(),
            }
            for r in data.get("rooms", [])
            if r.get("devicePeerID") or r.get("peerId")
        ]
        if not rooms or not data.get("privateKey"):
            return self.async_abort(reason="invalid_import")
        key = bytes.fromhex(data["privateKey"])
        await self.async_set_unique_id(data.get("homePeerId") or crypto.public_key(key).hex())
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=data.get("houseName") or "DEVIreg Smart",
            data={
                CONF_PRIVATE_KEY: key.hex(),
                CONF_USER_NAME: data.get("userName", "Home Assistant"),
                CONF_HOUSE_NAME: data.get("houseName", ""),
                CONF_HOUSE_PEER_ID: data.get("homePeerId"),
                CONF_ROOMS: rooms,
            },
        )
