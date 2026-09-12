"""pydevismart - pure Python client for Danfoss DEVIreg Smart thermostats."""

from .crypto import create_private_key, public_key
from .device import MODES, DeviceState, DeviSmartDevice
from .discovery import HouseConfig, Room, pair_and_fetch_config
from .errors import (
    ConnectionClosed,
    DeviSmartError,
    GridError,
    NotConnected,
    PairingError,
    PeerRefused,
    ProtocolError,
)
from .schedule import Period, WeekSchedule
from .sdg.grid import GridConnection

__version__ = "0.1.0"
__all__ = [
    "MODES",
    "ConnectionClosed",
    "DeviSmartDevice",
    "DeviSmartError",
    "DeviceState",
    "GridConnection",
    "GridError",
    "HouseConfig",
    "NotConnected",
    "PairingError",
    "Period",
    "WeekSchedule",
    "PeerRefused",
    "ProtocolError",
    "Room",
    "create_private_key",
    "pair_and_fetch_config",
    "public_key",
]
