"""Command line tool: pairing, live monitoring, and simple control.

    python -m pydevismart pair   [--config devismart.json] [--user NAME]
    python -m pydevismart monitor [--config devismart.json] [--duration SEC]
    python -m pydevismart set --config devismart.json --device NAME|PEERID (--mode M | --temp T | --switch NAME on|off)

The config file is compatible with ha-devi-mqtt's devi_config.json (privateKey, rooms[].devicePeerID).
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import logging
import sys
from pathlib import Path

from . import crypto
from .device import MODES, DeviSmartDevice
from .discovery import pair_and_fetch_config
from .manager import GridManager


def _load(path: Path) -> dict:
    if not path.exists():
        raise SystemExit(f"config {path} not found; run `pair` first")
    return json.loads(path.read_text())


def _devices(cfg: dict) -> list[tuple[str, bytes]]:
    out = []
    for room in cfg.get("rooms", []):
        pid = room.get("devicePeerID") or room.get("peerId")
        if pid:
            out.append(
                (
                    room.get("name") or room.get("roomName") or pid[:8],
                    bytes.fromhex(pid),
                )
            )
    return out


async def cmd_pair(args: argparse.Namespace) -> None:
    path = Path(args.config)
    cfg = json.loads(path.read_text()) if path.exists() else {}
    if cfg.get("privateKey"):
        key = bytes.fromhex(cfg["privateKey"])
        print("Reusing existing private key")
    else:
        key = crypto.create_private_key()
    mgr = GridManager(key)
    grid = await mgr.grid()
    print(f"Connected to grid. Our peer ID: {grid.peer_id_hex}")
    print(
        "In the DEVI app: Settings -> Share house -> generate a code, then type it here (digits only)."
    )
    while True:
        otp = input("OTP: ").strip()
        if not otp:
            continue
        try:
            house = await pair_and_fetch_config(grid, otp, args.user)
            break
        except Exception as exc:  # noqa: BLE001
            print(f"Pairing failed: {exc}. Generate a fresh code and try again.")
    cfg.update(
        {
            "privateKey": key.hex(),
            "peerId": grid.peer_id_hex,
            "userName": args.user,
            "houseName": house.house_name,
            "homePeerId": house.house_peer_id,
            "rooms": [
                {"name": r.name, "devicePeerID": r.peer_id, "zone": r.zone}
                for r in house.rooms
            ],
        }
    )
    path.write_text(json.dumps(cfg, indent=2))
    print(f"Saved {path} with {len(house.rooms)} thermostat(s):")
    for r in house.rooms:
        print(f"  - {r.name}: {r.peer_id}")
    await mgr.close()


def _print_state(dev: DeviSmartDevice) -> None:
    s = dev.state
    print(
        f"[{dev.name}] conn={s.connected} mode={s.mode} state={s.control_state_name} heating={s.heating} "
        f"floor={s.temperature_floor} room={s.temperature_room} target={s.target_temperature} "
        f"alarms={s.alarms} wifi={s.wifi_strength_dbm}dBm fw={s.firmware} sn={s.serial_number}"
    )


async def cmd_monitor(args: argparse.Namespace) -> None:
    cfg = _load(Path(args.config))
    mgr = GridManager(bytes.fromhex(cfg["privateKey"]))
    devices = [DeviSmartDevice(mgr.grid, pid, name=name) for name, pid in _devices(cfg)]
    if not devices:
        raise SystemExit("no thermostats in config")
    for d in devices:
        d.add_listener(_print_state)
        await d.start()
    try:
        await asyncio.sleep(args.duration if args.duration > 0 else 10**9)
    finally:
        for d in devices:
            await d.stop()
        await mgr.close()
    if args.json:
        print(
            json.dumps(
                {d.name: dataclasses.asdict(d.state) for d in devices},
                default=str,
                indent=2,
            )
        )


async def cmd_set(args: argparse.Namespace) -> None:
    cfg = _load(Path(args.config))
    mgr = GridManager(bytes.fromhex(cfg["privateKey"]))
    match = [
        (n, p) for n, p in _devices(cfg) if args.device.lower() in (n.lower(), p.hex())
    ]
    if len(match) != 1:
        raise SystemExit(f"device {args.device!r} not found or ambiguous")
    name, pid = match[0]
    dev = DeviSmartDevice(mgr.grid, pid, name=name)
    await dev.start()
    try:
        if not await dev.wait_for_state(30):
            raise SystemExit("thermostat did not report state within 30s")
        _print_state(dev)
        if args.mode:
            await dev.set_mode(args.mode)
        if args.temp is not None:
            await dev.set_target_temperature(args.temp)
        if args.switch:
            await dev.set_switch(
                args.switch[0], args.switch[1].lower() in ("on", "1", "true")
            )
        await asyncio.sleep(3)
        _print_state(dev)
    finally:
        await dev.stop()
        await mgr.close()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="pydevismart")
    p.add_argument("-v", "--verbose", action="count", default=0)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("pair")
    a.add_argument("--config", default="devismart.json")
    a.add_argument("--user", default="Home Assistant")
    a.set_defaults(fn=cmd_pair)
    m = sub.add_parser("monitor")
    m.add_argument("--config", default="devismart.json")
    m.add_argument("--duration", type=float, default=0)
    m.add_argument("--json", action="store_true")
    m.set_defaults(fn=cmd_monitor)
    s = sub.add_parser("set")
    s.add_argument("--config", default="devismart.json")
    s.add_argument("--device", required=True)
    s.add_argument("--mode", choices=MODES)
    s.add_argument("--temp", type=float)
    s.add_argument("--switch", nargs=2, metavar=("NAME", "ON|OFF"))
    s.set_defaults(fn=cmd_set)
    args = p.parse_args(argv)
    logging.basicConfig(
        level=[logging.INFO, logging.DEBUG][min(args.verbose, 1)],
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.verbose < 2:
        logging.getLogger("pydevismart.sdg.mdg").setLevel(logging.INFO)
    try:
        asyncio.run(args.fn(args))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
