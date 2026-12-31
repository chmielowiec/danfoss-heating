"""Diagnostics (private key redacted)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_PRIVATE_KEY
from .runtime import HeatingConfigEntry

TO_REDACT = {CONF_PRIVATE_KEY}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: HeatingConfigEntry) -> dict[str, Any]:
    rt = entry.runtime_data
    grid = rt.manager.current
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "grid": {
            "connected": grid is not None,
            "endpoint": f"{grid.endpoint.host}:{grid.endpoint.port}" if grid and grid.endpoint else None,
            "last_rtt_ms": grid.last_rtt_ms if grid else None,
            "connect_failures": rt.manager.connect_failures,
        },
        "devices": rt.diagnostic_devices(),
    }
