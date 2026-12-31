"""Grid control-channel message codecs (protobuf over MESG)."""

from __future__ import annotations

from dataclasses import dataclass

from .. import protobuf as pb
from ..errors import ProtocolError

MSG_PROTOCOL_VERSION = 1
MSG_PING = 4
MSG_PONG = 5
MSG_CALL_REMOTE = 10
MSG_REMOTE_REPLY = 11
MSG_INCOMING_CALL = 12
MSG_INCOMING_CALL_REPLY = 13
MSG_PAIRINGS_REPLY = 21
MSG_PAIRINGS = 22
MSG_PAIR_REMOTE = 32
MSG_PAIR_REMOTE_REPLY = 33

PROTOCOL_VERSION_MAGIC = 0xF09D8CA8
PROTOCOL_MAJOR = 1
PROTOCOL_MINOR = 0

FORWARD_REMOTE_MAGIC = 0xF09D8C95
FORWARD_SIGNATURE = "Mdg-NaCl/binary"

# forward protocol commands (unencrypted, on the peer socket)
FWD_REQUEST = 0
FWD_HOLD = 1
FWD_REPLY = 2
FWD_ERROR = 3


def protocol_version() -> bytes:
    return bytes([MSG_PROTOCOL_VERSION]) + pb.encode(
        [
            (1, "fixed32", PROTOCOL_VERSION_MAGIC),
            (2, "varint", PROTOCOL_MAJOR),
            (3, "varint", PROTOCOL_MINOR),
        ]
    )


def parse_protocol_version(body: bytes) -> tuple[int, int, int]:
    f = pb.decode(body)
    return pb.get(f, 1, 0), pb.get(f, 2, -1), pb.get(f, 3, -1)


def ping(seq: int, delay_ms: int | None) -> bytes:
    fields = [(1, "varint", seq)]
    if delay_ms is not None:
        fields.append((2, "varint", delay_ms))
    return bytes([MSG_PING]) + pb.encode(fields)


def parse_pong(body: bytes) -> int:
    return pb.get(pb.decode(body), 1, -1)


def call_remote(req_id: int, peer_id_hex: str, protocol: str) -> bytes:
    return bytes([MSG_CALL_REMOTE]) + pb.encode(
        [(1, "varint", req_id), (2, "string", peer_id_hex), (3, "string", protocol)]
    )


def pair_remote(req_id: int, otp_server_part: str) -> bytes:
    return bytes([MSG_PAIR_REMOTE]) + pb.encode([(1, "varint", req_id), (2, "string", otp_server_part)])


@dataclass(frozen=True)
class PeerInfo:
    peer_id: str
    host: str
    port: int
    tunnel_id: bytes


@dataclass(frozen=True)
class PeerReply:
    id: int
    result: int
    peer: PeerInfo | None


@dataclass(frozen=True)
class IncomingCall:
    id: int
    peer: PeerInfo
    protocol: str


def _parse_peer_info(body: bytes) -> PeerInfo:
    peer = pb.decode(body)
    server = pb.decode(pb.get(peer, 4, b""))
    return PeerInfo(
        peer_id=pb.get_str(peer, 3),
        host=pb.get_str(server, 1),
        port=int(pb.get(server, 2, 0)),
        tunnel_id=bytes(pb.get(peer, 5, b"")),
    )


def parse_peer_reply(body: bytes) -> PeerReply:
    f = pb.decode(body)
    raw_peer = pb.get(f, 3)
    peer = _parse_peer_info(raw_peer) if raw_peer is not None else None
    return PeerReply(id=int(pb.get(f, 1, -1)), result=int(pb.get(f, 2, 1)), peer=peer)


def pairings(sequence: int, peer_id: bytes | None) -> bytes:
    fields = [(1, "varint", sequence)]
    if peer_id is not None:
        fields.append((2, "bytes", peer_id))
    return bytes([MSG_PAIRINGS]) + pb.encode(fields)


def parse_incoming_call(body: bytes) -> IncomingCall:
    fields = pb.decode(body)
    call_id = pb.get(fields, 1, -1)
    peer = _parse_peer_info(pb.get(fields, 2, b""))
    protocol = pb.get_str(fields, 3)
    if not 0 <= call_id <= 0xFFFFFFFF or not protocol or not peer.peer_id:
        raise ProtocolError("invalid incoming call")
    return IncomingCall(call_id, peer, protocol)


def incoming_call_reply(call_id: int, *, accept: bool) -> bytes:
    return bytes([MSG_INCOMING_CALL_REPLY]) + pb.encode([(1, "varint", call_id), (2, "varint", int(accept))])


def forward_request(tunnel_id: bytes) -> bytes:
    msg = pb.encode(
        [
            (1, "fixed32", FORWARD_REMOTE_MAGIC),
            (2, "varint", PROTOCOL_MAJOR),
            (3, "varint", PROTOCOL_MINOR),
            (4, "bytes", tunnel_id),
            (5, "string", FORWARD_SIGNATURE),
        ]
    )
    return bytes([FWD_REQUEST]) + msg


def parse_forward_reply_signature(body: bytes) -> str:
    return pb.get_str(pb.decode(body), 1)


def parse_forward_error(body: bytes) -> int:
    return int(pb.get(pb.decode(body), 1, -1))
