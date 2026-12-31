"""In-process fake of the SecureDeviceGrid: grid server, relay and a DEVIreg Smart thermostat.

Implements the *server* side of the MDG handshake independently from the client
code so the two sides check each other. Used by the end-to-end tests.
"""

from __future__ import annotations

import asyncio
import struct

from pydanfoss_heating import crypto
from pydanfoss_heating import dominion as dom
from pydanfoss_heating import protobuf as pb
from pydanfoss_heating.sdg import control
from pydanfoss_heating.sdg.mdg import (
    CMD_COOK,
    CMD_HELO,
    CMD_MESG,
    CMD_REDY,
    CMD_TELL,
    CMD_VOCH,
    CMD_WELC,
    HEADER,
    MAGIC,
)


def _pkt(cmd: int, body: bytes) -> bytes:
    return HEADER.pack(8 + len(body), MAGIC, cmd) + body


async def _read(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    hdr = await reader.readexactly(2)
    (ln,) = struct.unpack(">H", hdr)
    body = await reader.readexactly(ln)
    length, magic, cmd = HEADER.unpack(hdr + body[:8])
    assert magic == MAGIC
    return cmd, body[8:]


class ServerTunnel:
    """Server side of the mdglib tunnel."""

    def __init__(self, reader, writer, sk: bytes) -> None:
        self.r, self.w = reader, writer
        self.sk = sk
        self.pk = crypto.public_key(sk)
        self.k: bytes | None = None
        self.client_pk: bytes | None = None
        self._nonce = 1000

    async def handshake(self, ready_payload: bytes = b"") -> None:
        cmd, _ = await _read(self.r)
        assert cmd == CMD_TELL
        self.w.write(_pkt(CMD_WELC, self.pk))
        cmd, body = await _read(self.r)
        assert cmd == CMD_HELO, cmd
        client_temp_pk = body[:32]
        (n,) = struct.unpack_from(">Q", body, 32)
        zero = crypto.box_open(
            body[40:],
            b"CurveCP-client-H" + struct.pack(">Q", n),
            client_temp_pk,
            self.sk,
        )
        assert zero == bytes(64)
        temp_pk, temp_sk = crypto.keypair()
        cookie = crypto.random_bytes(96)
        long_nonce = crypto.random_bytes(16)
        cook = crypto.box(temp_pk + cookie, b"CurveCPK" + long_nonce, client_temp_pk, self.sk)
        self.w.write(_pkt(CMD_COOK, long_nonce + cook))
        cmd, body = await _read(self.r)
        assert cmd == CMD_VOCH
        assert body[:96] == cookie
        (n,) = struct.unpack_from(">Q", body, 96)
        self.k = crypto.beforenm(client_temp_pk, temp_sk)
        vouch = crypto.box_open_afternm(body[104:], b"CurveCP-client-I" + struct.pack(">Q", n), self.k)
        self.client_pk = vouch[:32]
        inner_nonce = vouch[32:48]
        inner = crypto.box_open(vouch[48:96], b"CurveCPV" + inner_nonce, self.client_pk, self.sk)
        assert inner == client_temp_pk, "vouch does not match temp key"
        assert vouch[96] == 0
        await self._send_enc(CMD_REDY, b"CurveCP-server-R", ready_payload)

    async def _send_enc(self, cmd: int, prefix: bytes, payload: bytes) -> None:
        n = self._nonce
        self._nonce += 1
        if cmd == CMD_MESG:
            payload = struct.pack(">H", len(payload)) + payload
        enc = crypto.box_afternm(payload, prefix + struct.pack(">Q", n), self.k)
        self.w.write(_pkt(cmd, struct.pack(">Q", n) + enc))
        await self.w.drain()

    async def send(self, payload: bytes) -> None:
        await self._send_enc(CMD_MESG, b"CurveCP-server-M", payload)

    async def recv(self) -> bytes:
        cmd, body = await _read(self.r)
        assert cmd == CMD_MESG
        (n,) = struct.unpack_from(">Q", body)
        plain = crypto.box_open_afternm(body[8:], b"CurveCP-client-M" + struct.pack(">Q", n), self.k)
        (ln,) = struct.unpack_from(">H", plain)
        return plain[2 : 2 + ln]


class FakeThermostat:
    """Minimal Dominion state machine."""

    def __init__(self) -> None:
        self.values: dict[int, bytes] = {
            dom.Msg.GLOBAL_SERIALNUMBER: struct.pack("<I", 10213154),
            dom.Msg.GLOBAL_SOFTWAREREVISION: struct.pack("<H", 0x0100),
            dom.Msg.GLOBAL_SOFTWAREBUILDREVISION: struct.pack("<H", 127),
            dom.Msg.GLOBAL_HARDWAREREVISION: struct.pack("<H", 0x0301),
            dom.Msg.SYSTEM_ROOM_NAME: bytes([32]) + b"Bathroom".ljust(32, b"\0"),
            dom.Msg.SYSTEM_HOUSE_NAME: bytes([32]) + bytes(32),  # never set -> zero filled
            dom.Msg.WIFI_CONNECT_SSID: bytes([0]),  # zero-length string (issue #19 shape)
            dom.Msg.SYSTEM_WIZARD_INFO: bytes([6, 1, 2, 0, 0, 40, 1]),  # devi 15K, room+floor, 1000 W
            dom.Msg.HEATING_TEMPERATURE_FLOOR: struct.pack("<h", 2450),
            dom.Msg.HEATING_TEMPERATURE_ROOM: struct.pack("<h", 2210),
            dom.Msg.SCHEDULER_CONTROL_INFO: bytes([dom.ControlState.AT_HOME]),
            dom.Msg.SCHEDULER_SETPOINT_COMFORT: struct.pack("<h", 2300),
            dom.Msg.SCHEDULER_SETPOINT_ECONOMY: struct.pack("<h", 1900),
            dom.Msg.SCHEDULER_SETPOINT_MANUAL: struct.pack("<h", 2100),
            dom.Msg.SCHEDULER_SETPOINT_TEMPORARY: struct.pack("<h", 2500),
            dom.Msg.SCHEDULER_SETPOINT_AWAY: struct.pack("<h", 1500),
            dom.Msg.SCHEDULER_SETPOINT_FROST_PROTECTION: struct.pack("<h", 500),
            dom.Msg.SYSTEM_HEATING_INFO: bytes([1]),
            dom.Msg.SYSTEM_ALARM_INFO: bytes([0]),
            dom.Msg.SYSTEM_UI_BRIGTHNESS: bytes([26]),
            dom.Msg.SYSTEM_INFO_FORECAST_ENABLED: bytes([0]),
            dom.Msg.MDG_CONNECTED_TO_SERVER: bytes([1]),
            dom.Msg.WIFI_CONNECTED_STRENGTH: struct.pack("<h", -51),
            dom.Msg.LOG_ENERGY_CONSUMPTION_7DAYS: struct.pack("<I", 3600 * 5),
            # Mon-Fri 06:00-08:00 + 16:00-22:30, Sat/Sun 07:00-22:30 (from the ha-devi-mqtt sample)
            dom.Msg.SCHEDULER_WEEK: bytes([28])
            + bytes.fromhex("868890d6868890d6868890d6868890d6868890d687d6000087d60000"),
            dom.Msg.SCHEDULER_WEEK_2: bytes([42]) + bytes(42),
        }
        self.writes: list[tuple[int, bytes]] = []

    def _pkt(self, code: int) -> bytes:
        payload = self.values[code]
        return dom.HEADER.pack(dom.MSG_CLASS_OF.get(code, 5), code, len(payload)) + payload

    def initial_dump(self) -> bytes:
        # leading garbage byte, as the real device does
        return b"\x00" + b"".join(self._pkt(c) for c in self.values)

    def handle(self, data: bytes) -> bytes:
        out = bytearray()
        pos = 0
        while pos < len(data):
            is_read = data[pos]
            cls, code, ln = dom.HEADER.unpack_from(data, pos + 1)
            payload = data[pos + 5 : pos + 5 + ln]
            pos += 5 + ln
            if is_read:
                if code in self.values:
                    out += self._pkt(code)
            else:
                self.writes.append((code, payload))
                if code == dom.Msg.SCHEDULER_CONTROL_MODE:
                    cmd = payload[0]
                    state = {
                        dom.ControlModeCmd.WEEKLY_SCHEDULE_ON: dom.ControlState.AT_HOME,
                        dom.ControlModeCmd.WEEKLY_SCHEDULE_OFF: dom.ControlState.MANUAL,
                        dom.ControlModeCmd.OFF_STATE_ON: dom.ControlState.OFF,
                        dom.ControlModeCmd.OFF_STATE_OFF: dom.ControlState.AT_HOME,
                        dom.ControlModeCmd.FROST_PROTECTION_ON: dom.ControlState.PAUSE,
                        dom.ControlModeCmd.FROST_PROTECTION_OFF: dom.ControlState.AT_HOME,
                        dom.ControlModeCmd.TEMPORARY_HOME_ON: dom.ControlState.AT_HOME_OVERRIDE,
                        dom.ControlModeCmd.TEMPORARY_HOME_OFF: dom.ControlState.AT_HOME,
                    }[cmd]
                    self.values[dom.Msg.SCHEDULER_CONTROL_INFO] = bytes([state])
                elif code in self.values:
                    self.values[code] = bytes(payload)
        return bytes(out)


class FakeGrid:
    """Grid control server + relay + one device, all on localhost."""

    def __init__(self) -> None:
        self.grid_sk = crypto.create_private_key()
        self.device_sk = crypto.create_private_key()
        self.device_pk = crypto.public_key(self.device_sk)
        self.thermostat = FakeThermostat()
        self.grid_server: asyncio.AbstractServer | None = None
        self.relay_server: asyncio.AbstractServer | None = None
        self.tunnels: dict[bytes, bytes] = {}
        self.device_sessions = 0
        self.drop_device_data = False  # simulate silent device
        self.refuse_calls = False
        self.grid_conns: list[ServerTunnel] = []
        self._writers: list[asyncio.StreamWriter] = []

    async def start(self) -> None:
        self.grid_server = await asyncio.start_server(self._grid_client, "127.0.0.1", 0)
        self.relay_server = await asyncio.start_server(self._relay_client, "127.0.0.1", 0)

    @property
    def grid_port(self) -> int:
        return self.grid_server.sockets[0].getsockname()[1]

    @property
    def relay_port(self) -> int:
        return self.relay_server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for s in (self.grid_server, self.relay_server):
            s.close()
        for w in list(self._writers):
            w.close()
        # Python 3.13 wait_closed() blocks until every client connection is gone;
        # a still-loaded HA entry may hold one, so never block teardown on it.
        for s in (self.grid_server, self.relay_server):
            try:
                await asyncio.wait_for(s.wait_closed(), 1)
            except TimeoutError:
                pass

    async def kill_grid_connections(self) -> None:
        for t in self.grid_conns:
            t.w.close()
        self.grid_conns.clear()

    async def _grid_client(self, reader, writer) -> None:
        self._writers.append(writer)
        t = ServerTunnel(reader, writer, self.grid_sk)
        try:
            await t.handshake()
            self.grid_conns.append(t)
            while True:
                msg = await t.recv()
                kind, body = msg[0], msg[1:]
                if kind == control.MSG_PROTOCOL_VERSION:
                    await t.send(control.protocol_version())
                elif kind == control.MSG_PING:
                    seq = pb.get(pb.decode(body), 1)
                    await t.send(bytes([control.MSG_PONG]) + pb.encode([(1, "varint", seq)]))
                elif kind == control.MSG_CALL_REMOTE:
                    f = pb.decode(body)
                    req_id = pb.get(f, 1)
                    peer_hex = pb.get_str(f, 2)
                    if self.refuse_calls or peer_hex != self.device_pk.hex():
                        reply = pb.encode([(1, "varint", req_id), (2, "varint", 1)])
                    else:
                        tunnel_id = crypto.random_bytes(16)
                        self.tunnels[tunnel_id] = self.device_pk
                        server = pb.encode([(1, "string", "127.0.0.1"), (2, "varint", self.relay_port)])
                        peer = pb.encode(
                            [
                                (3, "string", peer_hex),
                                (4, "message", server),
                                (5, "bytes", tunnel_id),
                            ]
                        )
                        reply = pb.encode(
                            [
                                (1, "varint", req_id),
                                (2, "varint", 0),
                                (3, "message", peer),
                            ]
                        )
                    await t.send(bytes([control.MSG_REMOTE_REPLY]) + reply)
        except (asyncio.IncompleteReadError, ConnectionError, AssertionError):
            pass
        finally:
            writer.close()

    async def _relay_client(self, reader, writer) -> None:
        self._writers.append(writer)
        try:
            hdr = await reader.readexactly(2)
            (ln,) = struct.unpack(">H", hdr)
            body = await reader.readexactly(ln)
            assert body[0] == control.FWD_REQUEST
            f = pb.decode(body[1:])
            tunnel_id = pb.get(f, 4)
            assert pb.get_str(f, 5) == control.FORWARD_SIGNATURE
            if tunnel_id not in self.tunnels:
                err = bytes([control.FWD_ERROR]) + pb.encode([(1, "varint", 7)])
                writer.write(struct.pack(">H", len(err)) + err)
                await writer.drain()
                return
            hold = bytes([control.FWD_HOLD])
            writer.write(struct.pack(">H", len(hold)) + hold)
            reply = bytes([control.FWD_REPLY]) + pb.encode([(1, "string", control.FORWARD_SIGNATURE)])
            writer.write(struct.pack(">H", len(reply)) + reply)
            await writer.drain()
            # now we *are* the device
            t = ServerTunnel(reader, writer, self.device_sk)
            await t.handshake(ready_payload=b"\x00")
            self.device_sessions += 1
            if not self.drop_device_data:
                await t.send(self.thermostat.initial_dump())
            while True:
                data = await t.recv()
                if self.drop_device_data:
                    continue
                resp = self.thermostat.handle(data)
                if resp:
                    await t.send(resp)
        except (asyncio.IncompleteReadError, ConnectionError, AssertionError):
            pass
        finally:
            writer.close()
