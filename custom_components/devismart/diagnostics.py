"""Diagnostics (private key redacted)."""

from __future__ import annotations

import dataclasses
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import DeviSmartConfigEntry
from .const import CONF_PRIVATE_KEY

TO_REDACT = {CONF_PRIVATE_KEY}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: DeviSmartConfigEntry
) -> dict[str, Any]:
    rt = entry.runtime_data
    grid = rt.manager.current
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "grid": {
            "connected": grid is not None,
            "endpoint": f"{grid.endpoint.host}:{grid.endpoint.port}"
            if grid and grid.endpoint
            else None,
            "last_rtt_ms": grid.last_rtt_ms if grid else None,
            "connect_failures": rt.manager.connect_failures,
        },
        "devices": [
            {
                "room": c.room_name,
                "peer_id": c.peer_id.hex(),
                "last_error": c.device.last_error,
                "state": {
                    k: (
                        str(v)
                        if not isinstance(v, (int, float, bool, str, type(None)))
                        else v
                    )
                    for k, v in dataclasses.asdict(c.data).items()
                },
            }
            for c in rt.coordinators
        ],
    }
