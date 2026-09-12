"""Exception hierarchy for pydevismart."""


class DeviSmartError(Exception):
    """Base class."""


class ProtocolError(DeviSmartError):
    """Malformed or unexpected data on the wire."""


class ConnectionClosed(DeviSmartError):
    """The transport was closed (by us or the remote)."""


class GridError(DeviSmartError):
    """The grid refused a request (e.g. unknown peer, peer offline)."""


class PeerRefused(GridError):
    """Forwarding was refused by the remote peer."""


class PairingError(DeviSmartError):
    """Pairing (OTP) failed."""


class NotConnected(DeviSmartError):
    """Operation requires an established connection."""
