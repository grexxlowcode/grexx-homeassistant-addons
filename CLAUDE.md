# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

Home Assistant add-on repository (GitHub: `grexxlowcode/grexx-homeassistant-addons`). It contains one add-on, **Energyboxx** (directory `energyboxx-gateway/`, slug `energyboxx_gateway`). It connects Home Assistant to the Energyboxx platform over one MQTT connection per home and is set up on its own ingress page:

- **Measurements up:** sensors mapped from the Energy dashboard or picked on the page, published on `<base>/energyboxx/<key>/<entity_id>/{unit_of_measurement,last_updated,state}`. The device gateway (`energyboxx-mqtt-subscriber`) stores them under that key.
- **Community data down:** `energyboxx/<env>/community/<id>/community_*` becomes `sensor.community_*`, plus the "Energyboxx Flow Params" dashboard.
- **Remote access:** frpc (wss to `ha.grexxconnect.com`) + nginx, with a fail-closed login check. Server side: k8s repo `auto/ha-tunnel`.

**Never change the slug**: existing installs would lose their options and stop receiving updates.

## Files (`energyboxx-gateway/`)

- `gateway.py` — entrypoint: options, MQTT clients per home, HA WebSocket loop, Energy dashboard automap, community sensors, notifications.
- `setup_page.py` + `setup.html` — the ingress page (NL/EN): `GET /api/state`, `POST /api/save` (writes options via the Supervisor, then restarts). Only the ingress IP may connect.
- `remote.py` + `nginx.conf` — remote access (access code parsing, frpc config, nginx template, login check).
- `create_dashboard.py` + `dashboard.json` — the Lovelace dashboard.
- `config.yaml` (options schema, `ingress: true`), `build.yaml`, `Dockerfile` (frpc from the frp GitHub releases with sha256), `translations/en.yaml` + `nl.yaml` (keep in sync), `DOCS.md`, `README.md`, `CHANGELOG.md` — update with every change and bump `version`.

## Testing Changes

```bash
cd energyboxx-gateway
python3 test_gateway.py && python3 test_setup_page.py   # needs paho-mqtt and websocket-client
python3 -m pyflakes *.py
docker build --build-arg BUILD_FROM=ghcr.io/home-assistant/aarch64-base:3.22 --build-arg BUILD_ARCH=aarch64 .
```

The setup page runs locally with `INGRESS_IP=*`, `OPTIONS_FILE`, `HA_WS_URL`, `HA_API_URL`, `SUPERVISOR_URL` and `HA_UPSTREAM` pointing at test services; `?lang=nl` forces Dutch. For a real Supervisor (ingress, saving, restart) use the devcontainer (`.devcontainer/devcontainer.json`, task `supervisor_run`, UI on port 7123), which mounts the repo as a local add-on.

## History

The repository used to hold separate add-ons: Energyboxx Flow Params (community data), Energyboxx Remote Access (tunnel) and, before that, an add-on that published HA states upstream. They were merged into this add-on in 1.0.0; see git history.
