"""Constants for the DEVIreg Smart integration."""

from __future__ import annotations

DOMAIN = "danfoss_heating"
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
PRESET_VACATION = "vacation"
PRESET_FROST = "frost_protection"
SERVICE_BOOST = "boost"
SERVICE_CANCEL_BOOST = "cancel_boost"
CONF_PEER_ID = "peer_id"
CONF_NAME_ROOM = "name"
SERVICE_SET_SCHEDULE = "set_schedule"
SERVICE_GET_SCHEDULE = "get_schedule"
