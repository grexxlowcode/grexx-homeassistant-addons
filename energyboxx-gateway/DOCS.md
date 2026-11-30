# Energyboxx — Documentation

Requires Home Assistant 2024.11.0 or newer on a 64-bit system (`aarch64` or `amd64`).

## Coming from Flow Params or Remote Access

Those add-ons are no longer in this repository. Install Energyboxx, set it up on its page, then uninstall the old add-on (don't run both: they write the same sensors and dashboard). The community sensors and the "Energyboxx Flow Params" dashboard keep their names.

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

### What is sent

Only the sensors mapped above, and only while they have a numeric state and a unit. Nothing else from your Home Assistant leaves your home. The log lists what is sent as what. A sensor that becomes `unavailable` or `unknown` is not sent until it has a value again. If Home Assistant itself stops responding, the add-on stops repeating values and reconnects.

For every mapped sensor the add-on sends its state, unit and timestamp when it changes, and repeats the latest value every 20 seconds so the platform knows it is still current.

## Community data

When the connection code names a community, the add-on subscribes to `energyboxx/<env>/community/<community>/#` on the same connection and sets every `community_*` field as a Home Assistant sensor `sensor.<field>` (other fields are ignored, so no existing entity is overwritten) (for example `sensor.community_power_import_kw`, in kW; `…_price_eur` in €/kWh). It also creates the "Energyboxx Flow Params" dashboard. After a Home Assistant restart the sensors are set again. With `homes` in different communities, only the first home's community is shown.

## Remote access

With remote access on and a connection code that includes remote access, the add-on opens one outgoing, encrypted connection (a WebSocket on `wss://ha.grexxconnect.com`, port 443) through which Energyboxx support can open this Home Assistant's web interface from the Energyboxx network. Nothing is opened on your router and Home Assistant still asks for a login.

- Home Assistant sees support as a connection from inside your system, so users marked "Can only log in from the local network" can also log in through remote access. Give them strong passwords too.
- For your safety remote access stops (and tells you why) when Home Assistant lets the add-on's network in without a password (`trusted_networks`) or is not set up yet. It checks this every 15 seconds and pauses while the check cannot run.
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

- **"not connected: no connection code is set" / "not valid" / "incomplete"** — copy the code again from the Energyboxx platform onto the setup page.
- **"broker rejected the connection code"** — the code was regenerated or revoked. Copy the new one from the platform.
- **"nothing is sent to Energyboxx yet"** — set up the Energy dashboard, or choose the sensors on the setup page.
- **A measurement is missing or wrong** — choose the right sensor on the setup page; the current value next to each choice helps. Set `log_level` to `debug` to see every value sent.
- **"The Energyboxx tunnel rejected the remote access part of the connection code"** — copy the connection code again from the platform.
- **"remote access stopped"** — see Remote access above (`trusted_networks` or onboarding).

## For platform developers: connection code format

The code is base64 (standard or URL-safe, padding optional) of a JSON object:

```json
{"v": 1, "host": "ess.grexxconnect.com", "port": 8883,
 "user": "<broker user>", "pass": "<broker password>",
 "base": "energyboxx/<env>/<secret>", "community": "<community case id>",
 "remote": {"home": "<tunnel home id>", "secret": "<hex HMAC>"}}
```

| Field | Required | Notes |
|---|---|---|
| `v` | yes | Format version, must be `1`. |
| `user`, `pass` | yes | Broker credentials. |
| `base` | yes | Topic prefix: the device gateway's `GATEWAY_BASE_TOPIC` (e.g. `energyboxx/prod`) plus the home's `homeBaseTopic`, exactly 3 non-empty segments, no `+` or `#`. While a shared broker account is used, make the last segment a random secret (at least 128 bits) so homes cannot write to each other's topics. Regenerate it to revoke a code. |
| `remote` | no | Remote access: `home` (DNS label, e.g. the case id with `:` → `-`) and `secret`. |
| `community` | no | The home's community case id; the add-on then shows that community's live data. No `/`, `+` or `#`. |
| `host`, `port` | no | Default `ess.grexxconnect.com:8883`. |

Extra fields are ignored. The broker account needs write access to `base/energyboxx/#` and read access to the community topics only. With a shared account, give it write-only access to homes' topics so it cannot discover other homes, and keep the `energyboxx` segment so it cannot overwrite `energyboxx/<env>/community/<id>/...`:

```
user <shared user>
topic write energyboxx/<env>/+/energyboxx/#
topic read energyboxx/<env>/community/#
```

`remote` is optional: `{"home": "<tunnel home id>", "secret": "<hex HMAC-SHA256 of home with the tunnel key>"}` (plus optional `server`, `port`; default `ha.grexxconnect.com:443`). With it the add-on offers remote access; the signing scheme is in the k8s repository (`auto/ha-tunnel/readme.md`). With `homes`, the first code that has `remote` is used.

Generate a test code:

```bash
python3 -c 'import base64,json;print(base64.urlsafe_b64encode(json.dumps({"v":1,"user":"u","pass":"p","base":"energyboxx/dev/secret"}).encode()).decode().rstrip("="))'
```
