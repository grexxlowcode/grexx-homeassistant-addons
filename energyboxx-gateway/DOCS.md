# Energyboxx Gateway — Documentation

Requires Home Assistant 2024.11.0 or newer on a 64-bit system (`aarch64` or `amd64`).

## Options

| Option | Required | Description |
|---|---|---|
| `connection_code` | for one home | The code from your home's "Connect Home Assistant" page on the Energyboxx platform. |
| sensor fields (below) | no | Override which sensor is sent as which measurement. Several sensors: separate them with commas. |
| `homes` | for several homes | One entry per Energyboxx home that this Home Assistant serves: `code` plus the sensor fields. |
| `log_level` | no | `debug`, `info` (default), `warning` or `error`. Hidden under "Show unused optional configuration options". `debug` logs every value sent. |

### What is sent as what

With one `connection_code`, the add-on reads your **Energy dashboard** (Settings → Dashboards → Energy) and sends:

| Sensor field | Energyboxx measurement | From the Energy dashboard |
|---|---|---|
| `electricity_used` | `electricityUsed1`, `electricityUsed2` | Grid consumption, first and second meter or tariff |
| `electricity_delivered` | `electricityDelivered1`, `electricityDelivered2` | Grid return, first and second |
| `gas` | `gas` | First gas source |
| `power` / `power_export` | `currentPower` / `currentPowerExport` | Grid power: a two-sensor setup as is; a single sensor is split into import (positive) and export (negative) |
| `solar` | `solarOut` | Solar power sensor (W) of each solar source |
| `battery_out` / `battery_in` | `batteryOut` (discharge) / `batteryIn` (charge) | Battery power, split the same way |
| `battery_soc` | `batterySoc` | Battery state of charge |
| `ev_in`, `ev_out`, `heat_pump` | `evIn`, `evOut`, `heatPumpIn` | Not in the Energy dashboard: fill these in yourself |

A field you fill in replaces what the Energy dashboard gives for that measurement; `electricity_used` and `electricity_delivered` take over both tariffs, and `power`/`power_export` and `battery_in`/`battery_out` take over both directions. Sensors you fill in are sent as they are, so use sensors that are positive in their direction (for example a separate import and export power sensor). External statistics (for example from an energy supplier's integration) are not sensors and are skipped.

### One Home Assistant, several homes

Leave `connection_code` empty and add one entry per home under `homes`, each with its own code and its own sensors (the Energy dashboard describes only one home, so it is not used here):

```yaml
homes:
  - code: <code of home A>
    electricity_used: sensor.meter_a_t1, sensor.meter_a_t2
    power: sensor.meter_a_power
  - code: <code of home B>
    electricity_used: sensor.meter_b_t1, sensor.meter_b_t2
```

## What is sent

Only the sensors mapped above, and only while they have a numeric state and a unit. Nothing else from your Home Assistant leaves your home. The log lists what is sent as what. A sensor that becomes `unavailable` or `unknown` is not sent until it has a value again. If Home Assistant itself stops responding, the add-on stops repeating values and reconnects.

For every mapped sensor the add-on sends its state, unit and timestamp when it changes, and repeats the latest value every 20 seconds so the platform knows it is still current.

For the platform's setup page the add-on also sends an **inventory**: what is mapped to which measurement, and (only for a single `connection_code`) the list of energy, power, gas and battery sensors with their name, unit and device, plus the sensors chosen in the Energy dashboard (not your prices, costs or individual devices). With `homes`, each home only receives its own mapping. Sensor changes are sent right away; device and Energy dashboard changes within 15 minutes.

## How it works

1. Reads the connection code(s) and connects to the Energyboxx broker over TLS, one connection per home.
2. Connects to Home Assistant over its WebSocket API, reads all states and the Energy dashboard, and follows `state_changed` events.
3. Publishes each mapped sensor as `<base>/energyboxx/<measurement>/<entity_id>/unit_of_measurement` (retained), `.../last_updated` and `.../state` (QoS 1).
4. Publishes the inventory as retained JSON on `<base>/inventory`.
5. Reconnects by itself when the broker or Home Assistant is unavailable.

## Troubleshooting

Problems show up as a notification in Home Assistant (the bell in the sidebar).

- **"cannot start: no connection code is set" / "not valid" / "incomplete"** — copy the code again from the Energyboxx platform; it is one long line of letters and digits.
- **"broker rejected the connection code"** — the code was regenerated or revoked. Generate a new one on the platform.
- **The platform shows no devices** — the add-on log says "No entities/devices for the inventory"; Home Assistant refused to list its registries. Restart the add-on and report the log line to Energyboxx support.
- **"nothing is sent to Energyboxx yet"** — set up the Energy dashboard, or fill in the sensor fields in the Configuration tab.
- **A measurement is missing or wrong** — the log lists what is sent as what; fix it in the Energy dashboard or fill in the sensor field. Set `log_level` to `debug` to see every value sent.

## For platform developers: connection code format

The code is URL-safe base64 (padding optional) of a JSON object:

```json
{"v": 1, "host": "ess.grexxconnect.com", "port": 8883,
 "user": "<broker user>", "pass": "<broker password>",
 "base": "energyboxx/<env>/<secret>"}
```

| Field | Required | Notes |
|---|---|---|
| `v` | yes | Format version, must be `1`. |
| `user`, `pass` | yes | Broker credentials. |
| `base` | yes | Topic prefix: the device gateway's `GATEWAY_BASE_TOPIC` (e.g. `energyboxx/prod`) plus the home's `homeBaseTopic`, exactly 3 non-empty segments, no `+` or `#`. While a shared broker account is used, make the last segment a random secret (at least 128 bits) so homes cannot write to each other's topics. Regenerate it to revoke a code. |
| `host`, `port` | no | Default `ess.grexxconnect.com:8883`. |

Extra fields are ignored. The broker account needs write access to `base/energyboxx/#` and `base/inventory` only. With a shared account, give it write-only access so it cannot discover other homes' topics, and keep the `energyboxx`/`inventory` segment so it cannot overwrite `energyboxx/<env>/community/<id>/...`:

```
user <shared user>
topic write energyboxx/<env>/+/energyboxx/#
topic write energyboxx/<env>/+/inventory
```

## For platform developers: inventory format

Retained, QoS 1, on `<base>/inventory`:

```json
{"v": 1, "generated_at": "<ISO time>",
 "energy": {"energy_sources": [{"type": "grid", "flow_from": [{"stat_energy_from": "sensor.p1_import"}],
                                "flow_to": [{"stat_energy_to": "sensor.p1_export"}]},
                               {"type": "solar", "stat_energy_from": "sensor.solar_energy"}]},
 "sensors": [{"entity_id": "sensor.p1_power", "name": "P1 power", "device_class": "power",
              "state_class": "measurement", "unit": "W",
              "device": {"name": "P1 Meter", "manufacturer": "HomeWizard", "model": "HWE-P1"}}],
 "mapping": {"electricityUsed1": ["sensor.p1_import"], "currentPower": ["sensor.p1_power"]}}
```

With `homes`, each home's inventory has `"energy": null`, `"sensors": []` and only its own `mapping`.

`energy` is `null` when the Energy dashboard is not set up. Per source only `type` and the `stat_*` sensor fields (except `stat_cost`) are kept from Home Assistant's `energy/get_prefs`. `device` is `null` for sensors without a device, or when Home Assistant refused to list devices (the add-on logs "No devices for the inventory").

Generate a test code:

```bash
python3 -c 'import base64,json;print(base64.urlsafe_b64encode(json.dumps({"v":1,"user":"u","pass":"p","base":"energyboxx/dev/secret"}).encode()).decode().rstrip("="))'
```
