# DEVIreg Smart for Home Assistant (pure Python)

A native Home Assistant integration and Python library for Danfoss **DEVIreg Smart** floor-heating
thermostats. No Java, no MQTT bridge, no add-on: the integration talks the thermostat's own
SecureDeviceGrid protocol directly from Home Assistant's Python process.

The protocol is a port of [OpenSDG](https://github.com/Sonic-Amiga/opensdg) (GPL-3.0); crypto comes from
libsodium via PyNaCl, which Home Assistant already ships.

## Why

The existing route (`ha-devi-mqtt` Java service → MQTT → HA discovery) has several failure modes:
a parser crash that leaves every entity `unknown`, no availability tracking, floor temperature reported
as room temperature, locale-broken energy values. This integration is push-based and designed around
reliability:

* one shared grid connection with keepalive pings and pong timeouts; devices reconnect through a fresh grid session automatically
* per-thermostat watchdog: probe after 15 s of silence, reconnect after 45 s, exponential backoff with jitter
* every write is followed by a read-back, so entity state always reflects what the thermostat accepted
* per-packet error isolation: one malformed field never drops the rest of the state
* entities are `unavailable` exactly when the thermostat is unreachable, never stale

## Install (HACS)

1. HACS → Integrations → ⋮ → Custom repositories → add `https://github.com/narolski/devismart` (Integration).
2. Install **DEVIreg Smart**, restart Home Assistant.
3. Settings → Devices & services → Add integration → **DEVIreg Smart**.
4. In the DEVI Smart app: Settings → Share house → generate a code. Enter it in the flow.
   The first code sometimes fails on the Danfoss side; generate another and retry.

All thermostats in the shared house are added, each as a device with:

| Platform | Entities |
|---|---|
| climate | thermostat (heat/off, presets schedule/manual/override/vacation/frost protection, target temperature, heating/idle action) |
| sensor | floor temperature, room temperature, control state, energy 7 d / 30 d / total, heating time, relay switch count, Wi-Fi signal |
| binary_sensor | heating, window open, cloud connected, floor sensor connected, 4 alarm flags, breakout tab |
| switch | minimum floor temperature, open-window detection, forecast, screen lock |
| number | comfort/economy/manual/vacation/frost setpoints, min/max floor temperature, display brightness |
| select | control mode |

### Migrating from ha-devi-mqtt

Your existing `devi_config.json` already contains a paired private key and the thermostat peer IDs, so
you do not need to pair again. Copy the file next to this repo and run:

```
python -m pydevismart monitor --config devi_config.json --duration 20
```

to confirm live data, then add the integration through the UI (pairing) or import the file by calling the
`devismart` config flow with source `import` and the JSON contents (developer tooling).

## Library / CLI

```
uv venv && . .venv/bin/activate && uv pip install -e .
pydevismart pair                       # OTP pairing, writes devismart.json
pydevismart monitor                    # live state stream
pydevismart set --device Bathroom --mode manual --temp 22.5
pydevismart set --device Bathroom --switch forecast on
```

```python
from pydevismart import GridManager, DeviSmartDevice
mgr = GridManager(private_key)
dev = DeviSmartDevice(mgr.grid, peer_id, name="Bathroom")
dev.add_listener(lambda d: print(d.state.current_temperature, d.state.mode))
await dev.start()
await dev.set_mode("manual"); await dev.set_target_temperature(22.5)
```

## Development

```
uv venv --python 3.13 .venv && . .venv/bin/activate
uv pip install pynacl pytest pytest-asyncio pytest-homeassistant-custom-component
python -m pytest -q          # unit + end-to-end tests against an in-process fake grid + thermostat
./scripts/sync_vendor.sh     # copy pydevismart into custom_components/devismart after library changes
```

`tests/fake_grid.py` implements the *server* side of the grid, relay and thermostat independently of the
client code, so the two halves verify each other. The grid handshake has also been verified against the
real Danfoss grid.

## Limitations

* The thermostat has no LAN API; all traffic goes through Danfoss's grid servers (same as the app).
* Weekly schedule editing is not exposed yet (read/write of the raw schedule is straightforward to add).
* Danfoss Icon controllers are not supported.
