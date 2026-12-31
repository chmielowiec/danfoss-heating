"""Exercise iOS sharing over a local relay using the established MDG tunnel."""

import asyncio
import json
from struct import pack
from unittest.mock import AsyncMock, patch

import pytest

from pydevismart import crypto
from pydevismart import protobuf as pb
from pydevismart.discovery import pair_and_fetch_icon_config
from pydevismart.dominion import CONFIG_PROTOCOL_NAME
from pydevismart.errors import ConnectionClosed, PairingError
from pydevismart.sdg import control
from pydevismart.sdg.framing import read_frame, write_frame
from pydevismart.sdg.grid import GridConnection
from pydevismart.sdg.mdg import MDGTunnel


@pytest.mark.parametrize("outcome", ["confirmed", "wrong_phone", "bad_code"])
async def test_icon_ios_callback(outcome):
    phone_pk, phone_sk = crypto.keypair()
    controller_pk, _ = crypto.keypair()
    grid = GridConnection(crypto.create_private_key(), timeout=2)
    config = json.dumps({"houseName": "Test Icon", "housePeerId": controller_pk.hex()}).encode()
    forwarded_tunnel = b"test tunnel"
    phone_result = asyncio.get_running_loop().create_future()

    async def relay(reader, writer):
        phone = MDGTunnel(
            reader, writer, phone_sk if outcome != "wrong_phone" else crypto.create_private_key(), timeout=2
        )
        try:
            assert (await read_frame(reader, timeout=2))[2:] == control.forward_request(forwarded_tunnel)
            reply = bytes([control.FWD_REPLY]) + pb.encode([(1, "string", control.FORWARD_SIGNATURE)])
            await write_frame(writer, pack(">H", len(reply)) + reply, timeout=2)
            assert await phone.handshake() == b"\x00"
            request = json.loads(await phone.recv())
            await phone.send(pack("<II", 0, len(config)) + config[:12])
            await phone.send(config[12:])
        except Exception as exc:
            phone_result.set_exception(exc)
        else:
            phone_result.set_result(request)
        finally:
            await phone.close()

    server = await asyncio.start_server(relay, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]

        def invite(call_id, peer_id, protocol):
            endpoint = pb.encode([(1, "string", "127.0.0.1"), (2, "varint", port)])
            peer = pb.encode([(3, "string", peer_id.hex()), (4, "bytes", endpoint), (5, "bytes", forwarded_tunnel)])
            return pb.encode([(1, "varint", call_id), (2, "bytes", peer), (3, "string", protocol)])

        async def pair(otp, *, on_peer):
            assert otp == "123-456-789"
            await on_peer(phone_pk)
            await grid._dispatch(control.MSG_INCOMING_CALL, invite(1, controller_pk, CONFIG_PROTOCOL_NAME))
            await grid._dispatch(control.MSG_INCOMING_CALL, invite(2, phone_pk, "dominion-1.0"))
            # The phone can call before the pairing coroutine has returned; no acceptance yet.
            await grid._dispatch(control.MSG_INCOMING_CALL, invite(3, phone_pk, CONFIG_PROTOCOL_NAME))
            assert sent.await_count == 3
            if outcome == "bad_code":
                raise PairingError("pairing result mismatch")
            return phone_pk

        with (
            patch.object(grid, "_send_control", new_callable=AsyncMock) as sent,
            patch("pydevismart.discovery.PairingConnection", autospec=True) as pairing,
        ):
            pairing.return_value.pair.side_effect = pair
            if outcome == "confirmed":
                result = await pair_and_fetch_icon_config(grid, "123-456-789", "HA", ios=True)
                assert result.house_name == "Test Icon"
                assert result.controller_peer_id == controller_pk
                assert await asyncio.wait_for(phone_result, 2) == {
                    "phoneName": "HA", "phonePublicKey": grid.peer_id_hex, "chunkedMessage": True
                }
            elif outcome == "wrong_phone":
                with pytest.raises(PairingError, match="configuration connection"):
                    await pair_and_fetch_icon_config(grid, "123-456-789", "HA", ios=True)
                with pytest.raises(ConnectionClosed):
                    await asyncio.wait_for(phone_result, 2)
            else:
                with pytest.raises(PairingError, match="pairing result mismatch"):
                    await pair_and_fetch_icon_config(grid, "123-456-789", "HA", ios=True)
                assert not phone_result.done()

            await grid._dispatch(control.MSG_INCOMING_CALL, invite(4, phone_pk, CONFIG_PROTOCOL_NAME))
            assert [call.args[0] for call in sent.await_args_list] == [
                control.pairings(0, phone_pk),
                control.incoming_call_reply(1, accept=False),
                control.incoming_call_reply(2, accept=False),
                control.incoming_call_reply(3, accept=outcome != "bad_code"),
                control.pairings(1, None),
                control.incoming_call_reply(4, accept=False),
            ]
