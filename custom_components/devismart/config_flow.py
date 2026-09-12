"""Config flow: pair with the DEVI app using a one-time code."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import (
    CONF_HOUSE_NAME,
    CONF_HOUSE_PEER_ID,
    CONF_OTP,
    CONF_PRIVATE_KEY,
    CONF_ROOMS,
    CONF_USER_NAME,
    DOMAIN,
    ROOM_NAME,
    ROOM_PEER_ID,
)
from .pydevismart import crypto
from .pydevismart.discovery import pair_and_fetch_config
from .pydevismart.errors import GridError, PairingError, PeerRefused
from .pydevismart.manager import GridManager

_LOGGER = logging.getLogger(__name__)

STEP_USER = vol.Schema(
    {
        vol.Required(CONF_USER_NAME, default="Home Assistant"): str,
        vol.Required(CONF_OTP): str,
    }
)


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

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                manager = await self._manager_get()
                grid = await manager.grid()
                house = await pair_and_fetch_config(
                    grid, user_input[CONF_OTP], user_input[CONF_USER_NAME]
                )
            except (PairingError, PeerRefused) as exc:
                _LOGGER.debug("Pairing failed: %s", exc)
                errors["base"] = "invalid_otp"
            except GridError as exc:
                _LOGGER.debug("Grid error: %s", exc)
                errors["base"] = (
                    "invalid_otp" if "pairing" in str(exc) else "cannot_connect"
                )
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
                        CONF_ROOMS: [
                            {ROOM_NAME: r.name, ROOM_PEER_ID: r.peer_id}
                            for r in house.rooms
                        ],
                    },
                )
        return self.async_show_form(
            step_id="user", data_schema=STEP_USER, errors=errors
        )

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
        await self.async_set_unique_id(
            data.get("homePeerId") or crypto.public_key(key).hex()
        )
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
