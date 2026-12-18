# Energyboxx — Documentation

Requires Home Assistant 2024.11.0 or newer on a 64-bit system (`aarch64` or `amd64`).

## Installation

1. In Home Assistant, go to **Settings → Apps → App store**, open the **⋮** menu, choose **Repositories** and add `https://github.com/grexxlowcode/grexx-homeassistant-addons`.
2. Install **Energyboxx** and start it.
3. Click **Open web UI** (or **Energyboxx** in the sidebar).
4. Paste the connection code from the Energyboxx platform, check per measurement that the right sensor is chosen, and save. The add-on restarts with the new settings.

Had an older Energyboxx add-on installed? Uninstall it once this one is set up: both write the same sensors and dashboard.

## Setup page

Everything is set up on the add-on's own page: **Settings → Apps → Energyboxx → Open web UI**, or **Energyboxx** in the sidebar. It is in Dutch or English, following your browser, and contains step-by-step instructions. The page:

- takes the **connection code** (and, for one Home Assistant that serves several Energyboxx homes, one code per home);
- shows per measurement a dropdown of matching sensors (kWh, W, m³, %) with their current value, and what the Energy dashboard fills in automatically;
- switches **remote access** on or off (when the connection code includes it);
- shows live whether measurements are sent, community data arrives and remote access is on.

Saving writes the add-on options and restarts the add-on. Codes are never shown back on the page. The page is only reachable through Home Assistant (ingress), for Home Assistant administrators.

The Configuration tab holds the same options for advanced use:

| Option | Description |
|---|---|
| `connection_code` | The connection code of a single home. |
| sensor fields | Override per measurement which sensors are sent; several sensors separated by commas. |
| `homes` | One entry per Energyboxx home: `code` plus the sensor fields. |
| `flip_power_result_kw` | Show the community result as positive when the community exports (default on). |
| `remote_access` | Remote access on/off (default on) when the connection code includes it. |
| `log_level` | `debug`, `info` (default), `warning` or `error`. |

### What is sent as what

The add-on reads your **Energy dashboard** (Settings → Dashboards → Energy) for a single home and sends:

| Sensor field | Energyboxx measurement | From the Energy dashboard | Kind |
|---|---|---|---|
| `electricity_used` | `electricityUsed1`, `electricityUsed2` | Grid consumption, first and second meter or tariff | kWh meter reading |
| `electricity_delivered` | `electricityDelivered1`, `electricityDelivered2` | Grid return, first and second | kWh meter reading |
| `gas` | `gas` | First gas source | m³ meter reading |
| `power` (and `power_export`) | `currentPower` | Grid power as one signed value: positive while importing, negative while exporting. A single signed sensor as is (an inverted one flipped); with separate import and export sensors the add-on sends import − export | live W |
| `solar` | `solarOut` | Solar energy produced, per solar source | kWh meter reading |
| `battery_in` / `battery_out` | `batteryIn` (charged) / `batteryOut` (discharged) | Energy into / out of the battery | kWh meter reading |
| `battery_soc` | `batterySoc` | Battery state of charge | % |
| `ev_in`, `ev_out`, `heat_pump` | `evIn`, `evOut`, `heatPumpIn` | Not in the Energy dashboard: choose them yourself | kWh meter reading |

Solar, battery, EV and heat pump are meter readings (ever increasing kWh) because Energyboxx calculates the energy per quarter from them; only grid power is live power. A sensor you choose on the setup page (or fill in in the Configuration tab) replaces what the Energy dashboard gives for that measurement; `electricity_used` and `electricity_delivered` take over both tariffs, and `power`/`power_export` together take over grid power. External statistics (for example from an energy supplier's integration) are not sensors and are skipped.

### One Home Assistant, several homes

Add one home per code on the setup page (or under `homes` in the Configuration tab), each with its own sensors. The Energy dashboard describes only one home, so it is not used then.

### What is sent

Only the sensors mapped above, and only while they have a numeric state and a unit. Nothing else from your Home Assistant leaves your home. The log lists what is sent as what. A sensor that becomes `unavailable` or `unknown` is not sent until it has a value again. If Home Assistant itself stops responding, the add-on stops repeating values and reconnects.

For every mapped sensor the add-on sends its state, unit and timestamp when it changes, and repeats the latest value every 20 seconds so the platform knows it is still current.

## Community data

The add-on subscribes to `energyboxx/<community key>/community/#` on the same connection (the community key is the middle part of `base`) and sets every `community_*` field as a Home Assistant sensor `sensor.<field>` (other fields are ignored, so no existing entity is overwritten) (for example `sensor.community_power_import_kw`, in kW; `…_price_eur` in €/kWh). It also creates the "Energyboxx Flow Params" dashboard. After a Home Assistant restart the sensors are set again. With `homes` in different communities, only the first home's community is shown.

## Remote access

With remote access on and a connection code that includes remote access, the add-on opens one outgoing, encrypted connection (a WebSocket on `wss://ha.grexxconnect.com`, port 443) through which Energyboxx support can open this Home Assistant's web interface from the Energyboxx network. Nothing is opened on your router and Home Assistant still asks for a login.

- Home Assistant sees support as a connection from inside your system, so users marked "Can only log in from the local network" can also log in through remote access. Give them strong passwords too.
- For your safety remote access stops (and tells you why) when Home Assistant lets the add-on's network in without a password (`trusted_networks`) or is not set up yet, until you fix that and restart the add-on. It checks this every 15 seconds and pauses while the check cannot run.
- Switch it off on the setup page at any time; the connection ends immediately.

## How it works

1. Reads the connection code(s) and connects to the Energyboxx broker over TLS, one connection per home.
2. Connects to Home Assistant over its WebSocket API, reads all states and the Energy dashboard, and follows `state_changed` events.
3. Publishes each mapped sensor as `<base>/energyboxx/<measurement>/<entity_id>/unit_of_measurement` (retained), `.../last_updated` and `.../state` (QoS 1).
4. Receives community data and sets it as Home Assistant sensors.
5. Runs `frpc` (0.72) and nginx for remote access; nginx strips `X-Forwarded-*` headers, which Home Assistant would otherwise refuse.
6. Serves the setup page on the ingress port. Reconnects by itself when the broker, the tunnel or Home Assistant is unavailable.

## Troubleshooting

Problems show up as a notification in Home Assistant (the bell in the sidebar), and on the setup page.

- **"Energyboxx is not connected: no connection code is set"** — paste the connection code on the setup page and save.
- **"…the connection code is not valid" / "…is incomplete"** — the code is damaged, usually because only part of it was copied. Copy it again from the Energyboxx platform onto the setup page.
- **"the Energyboxx broker rejected the connection code"** — the code was regenerated or revoked. Copy the new one from the platform.
- **"nothing is sent to Energyboxx yet"** — no sensor is mapped. Set up the Energy dashboard, or choose the sensors on the setup page.
- **A measurement is missing or wrong** — choose the right sensor on the setup page; the current value next to each choice helps. A sensor without a numeric value and a unit is not sent. Set `log_level` to `debug` to see every value sent.
- **The setup page says your code does not include remote access** — the connection code has no remote access part. Ask Energyboxx for a code with remote access.
- **"The Energyboxx tunnel rejected the remote access part of the connection code"** — copy the connection code again from the platform. Still rejected? Contact Energyboxx support.
- **"Energyboxx remote access stopped: Home Assistant lets this add-on's network log in without a password"** — remove that network from the `trusted_networks` auth provider and restart Home Assistant, then restart the add-on to turn remote access back on.
- **"Energyboxx remote access stopped: Home Assistant is not set up yet"** — finish Home Assistant onboarding, then restart the add-on.

## For platform developers: connection code format

The code is base64 (standard or URL-safe, padding optional) of a JSON object:

```json
{"v": 1, "host": "ess.grexxconnect.com", "port": 8883,
 "user": "<broker user>", "pass": "<broker password>",
 "base": "energyboxx/<community key>/<case id with : → ->",
 "remote": {"home": "<case id with : → ->", "secret": "<hex HMAC>"}}
```

| Field | Required | Notes |
|---|---|---|
| `v` | yes | Format version, must be `1`. |
| `user`, `pass` | yes | The community's Energylink username and password (broker user `<community key>-publisher`). |
| `base` | yes | `energyboxx/<community key>/<home id>`: the community's **Energylink mqtt key** and the home's case id with `:` replaced by `-` (e.g. `1-10174-32857`, the same value as `remote.home`). Exactly 3 non-empty segments, no `+` or `#`, and the last one is not `community`. |
| `remote` | no | Remote access: `home` (DNS label, e.g. the case id with `:` → `-`) and `secret`. |
| `host`, `port` | no | Default `ess.grexxconnect.com:8883`. |

Extra fields are ignored. The community's broker account (`<community key>-publisher`) already has `topic readwrite energyboxx/<community key>/#`, which covers both the measurements and the community data; no other topics are used. Note that this lets a code holder read the whole community subtree, including other homes' topics.

Topics:

```
up:   energyboxx/<community key>/<home id>/energyboxx/<key>/<entity_id>/{state,unit_of_measurement,last_updated}
down: energyboxx/<community key>/community/<field>
```

`remote` is optional: `{"home": "<tunnel home id>", "secret": "<hex HMAC-SHA256 of home with the tunnel key>"}` (plus optional `server`, `port`; default `ha.grexxconnect.com:443`). With it the add-on offers remote access; the signing scheme is in the k8s repository (`auto/ha-tunnel/readme.md`). With `homes`, the first code that has `remote` is used.

Generate a test code:

```bash
python3 -c 'import base64,json;print(base64.urlsafe_b64encode(json.dumps({"v":1,"user":"u","pass":"p","base":"energyboxx/dev/secret"}).encode()).decode().rstrip("="))'
```
