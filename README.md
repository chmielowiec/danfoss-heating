# Danfoss Heating for Home Assistant (pure Python)

## Danfoss Icon support in this fork

Install `chmielowiec/danfoss-heating` as a custom integration from its default branch.
In **Settings → Devices & services → Add integration**,
select **Danfoss Heating**, then choose how to connect to the Icon controller.

- **Pair with an Android or iPhone sharing code:** in the Danfoss Icon app, open **Settings → Share house**
  (or **Share home**) and generate a new code. Choose the option for your phone in Home Assistant,
  enter the code, and keep the app open. Home Assistant creates its own key and gets the controller ID
  from the app. On iOS, the app sends the configuration over a callback through the Danfoss grid.
- **Use an existing paired key:** stop any other client that uses the same paired identity, then
  enter the **existing paired private key** as 64 hex characters and the **Icon controller peer ID**
  (not the public key derived from the private key) as 64 hex characters. If your private key is
  stored as a 32-byte binary file, encode it as hex before entering it.
- Rooms appear automatically as `climate` entities. The integration supports reading room temperature,
  selecting Home/Away/Sleep presets, and changing the temperature for the active preset. Heating/cooling
  selection stays at the controller.
- Each room also has a heating binary sensor based on the action reported by the controller.
- The **Danfoss Icon Controller** device groups its rooms and shows the connection status and any
  reported firmware and hardware versions. Use its connection sensor to tell a controller outage
  apart from a single room's communication problem.
- The climate control displays a requested setpoint immediately while the controller confirms it.
  If the preset readback doesn't confirm the request, Home Assistant reads it again and falls back
  to the last reported setpoint. The controller's separate target is visible as the read-only
  `reported_target_temperature` attribute.
- Separate Home, Away and Sleep numbers edit each preset without activating it. The communication
  diagnostic reports a room communication fault only when the controller supplies a known status.
  The slow-window output duty cycle (%) diagnostic is disabled by default; enable it per room if
  your controller reports it. It is not a measurement of energy use.
- Native entities do not take over the old MQTT registry entries automatically.
  Check existing dashboards and automation targets before retiring the MQTT entities.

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

1. HACS → Integrations → ⋮ → Custom repositories → add `https://github.com/chmielowiec/danfoss-heating` (Integration).
2. Install **Danfoss Heating**, restart Home Assistant.
3. Settings → Devices & services → Add integration → **Danfoss Heating** → **Pair with a code from the DEVI Smart app**.
4. In the DEVI Smart app: Settings → Share house → generate a code. Enter it in the flow.
   The first code sometimes fails on the Danfoss side; generate another and retry.

All thermostats in the shared house are added, each as a device with:

| Platform | Entities |
|---|---|
| climate | thermostat (heat/off, presets schedule/manual/home/away/vacation/frost protection, target temperature, heating/idle action) |
| sensor | floor temperature, room temperature, control state, energy 7 d / 30 d / total, heating time, relay switch count, Wi-Fi signal |
| binary_sensor | heating, window open, cloud connected, floor sensor connected, 4 alarm flags, breakout tab |
| switch | minimum floor temperature, open-window detection, forecast, screen lock |
| number | comfort/economy/manual/vacation/frost setpoints, min/max floor temperature, display brightness |
| select | control mode |

### Automating the thermostat

Everything the app can do is exposed as entities and services, so ordinary HA automations work:

| Goal | How |
|---|---|
| Follow the weekly schedule | `climate.set_preset_mode` → `schedule` |
| Force comfort now, until the next scheduled change | preset `home` (the thermostat's "override") |
| Force economy (cheap-hours / nobody home) | preset `away` = manual mode at the economy setpoint |
| Fixed temperature | preset `manual` + `climate.set_temperature`, or `number.<room>_manual_setpoint` |
| Frost protection / off | preset `frost_protection` / `climate.turn_off` |
| Heat hard for a while, then go back | `devismart.boost` (temperature + duration), `devismart.cancel_boost` |
| Change comfort/economy levels themselves | `number.<room>_comfort_at_home_setpoint`, `number.<room>_economy_asleep_away_setpoint` |
| Rewrite the weekly schedule | `devismart.set_schedule`, read with `devismart.get_schedule` or the climate `schedule` attribute |

Electricity price example (cheap hours → comfort, expensive → economy):

```yaml
automation:
  - alias: Floor heating follows electricity price
    trigger:
      - platform: state
        entity_id: sensor.electricity_price_level
    action:
      - choose:
          - conditions: "{{ trigger.to_state.state == 'cheap' }}"
            sequence:
              - service: climate.set_preset_mode
                target: {entity_id: climate.lazienka}
                data: {preset_mode: home}
          - conditions: "{{ trigger.to_state.state == 'expensive' }}"
            sequence:
              - service: climate.set_preset_mode
                target: {entity_id: climate.lazienka}
                data: {preset_mode: away}
        default:
          - service: climate.set_preset_mode
            target: {entity_id: climate.lazienka}
            data: {preset_mode: schedule}
```

After a shower (humidity spike) example:

```yaml
  - alias: Warm bathroom floor after shower
    trigger:
      - platform: numeric_state
        entity_id: sensor.czujnik_wilgotnosci_wilgotnosc
        above: 75
    action:
      - service: devismart.boost
        target: {entity_id: climate.lazienka}
        data: {temperature: 27, duration: "00:45:00"}
```

Weekly schedule (up to 5 "at home" periods per day, 30-minute steps; days omitted = economy all day):

```yaml
service: devismart.set_schedule
target: {entity_id: climate.lazienka}
data:
  schedule:
    mon: ["06:00-08:00", "16:00-22:30"]
    tue: ["06:00-08:00", "16:00-22:30"]
    wed: ["06:00-08:00", "16:00-22:30"]
    thu: ["06:00-08:00", "16:00-22:30"]
    fri: ["06:00-08:00", "16:00-22:30"]
    sat: ["07:00-22:30"]
    sun: ["07:00-22:30"]
```

Boost state lives in HA memory: if HA restarts mid-boost the thermostat stays in manual mode at the boost temperature until you change it.

### Migrating from ha-devi-mqtt

Your existing `devi_config.json` already contains a paired private key and the thermostat peer IDs, so
you do not need to pair again (and the app's "sending settings is not possible" error is avoided).
In the config flow choose **Use an existing key** and paste `privateKey` and `rooms[].devicePeerID`.
The flow connects to the thermostat to verify the key before creating the entry.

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
uv run --no-project --python 3.14 --with . --with-requirements requirements_test.txt python -m pytest -q
./scripts/sync_vendor.sh     # copy pydevismart into custom_components/devismart after library changes
```

The Validate workflow also tests the library on Python 3.12, builds and checks the wheel, verifies
that the bundled library matches the source, and runs Hassfest and HACS metadata checks. The HACS
catalog check is informational for this custom repository.

`tests/fake_grid.py` implements the *server* side of the grid, relay and thermostat independently of the
client code, so the two halves verify each other. The grid handshake has also been verified against the
real Danfoss grid.

## Limitations

* The thermostat has no LAN API; all traffic goes through Danfoss's grid servers (same as the app).
* Vacation periods with explicit start/end dates are not exposed (the `vacation` preset starts one immediately).
* The upstream DEVIreg integration does not support Danfoss Icon. This fork adds support for an already-paired Icon controller as described above.
