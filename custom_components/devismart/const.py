"""Constants for the DEVIreg Smart integration."""

from __future__ import annotations

DOMAIN = "devismart"
MANUFACTURER = "Danfoss"
MODEL = "DEVIreg Smart"

CONF_PRIVATE_KEY = "private_key"
CONF_USER_NAME = "user_name"
CONF_HOUSE_NAME = "house_name"
CONF_HOUSE_PEER_ID = "house_peer_id"
CONF_ROOMS = "rooms"
CONF_OTP = "otp"

ROOM_NAME = "name"
ROOM_PEER_ID = "peer_id"

PLATFORMS = ["climate", "sensor", "binary_sensor", "switch", "number", "select"]

# preset names shown in HA; keep the DEVI app vocabulary
PRESET_SCHEDULE = "schedule"
PRESET_MANUAL = "manual"
PRESET_OVERRIDE = "override"
PRESET_VACATION = "vacation"
PRESET_FROST = "frost_protection"
