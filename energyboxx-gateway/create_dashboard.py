#!/usr/bin/env python3
"""Create or update the "Energyboxx Flow Params" Lovelace dashboard.

Lovelace dashboards are only reachable over the Home Assistant WebSocket API,
so this talks to the Supervisor's core WebSocket proxy using SUPERVISOR_TOKEN.
"""

import json
import os
import sys

from websocket import create_connection

WS_URL = os.environ.get("HA_WS_URL", "ws://supervisor/core/websocket")
CONFIG_FILE = os.environ.get("DASHBOARD_FILE", "/app/dashboard.json")

URL_PATH = "energyboxx-flow-params"
TITLE = "Energyboxx Flow Params"
ICON = "mdi:home-group"

TIMEOUT = 30

# The sign hint follows flip_power_result_kw.
SIGN_HINT_TOKEN = "RESULT_SIGN_HINT"
SIGN_HINT_FLIPPED = (
    "positive means the community is exporting more than it imports, "
    "negative means it is importing more."
)
SIGN_HINT_RAW = (
    "positive means the community is importing more than it exports, "
    "negative means it is exporting more."
)


def log(message):
    print(message, flush=True)


# The update entity's id follows the add-on name at install time, so it is looked up.
UPDATE_ENTITY_TOKEN = "ADDON_UPDATE_ENTITY"
FALLBACK_UPDATE_ENTITY = "update.energyboxx_update"
# The slug is <repository hash>_energyboxx_gateway (or local_energyboxx_gateway), so match on its end.
UPDATE_UNIQUE_ID_SUFFIX = "energyboxx_gateway_version_latest"


def load_config(update_entity):
    with open(CONFIG_FILE) as handle:
        raw = handle.read()

    flipped = os.environ.get("FLIP_POWER_RESULT_KW", "true").lower() == "true"
    hint = SIGN_HINT_FLIPPED if flipped else SIGN_HINT_RAW
    raw = raw.replace(SIGN_HINT_TOKEN, hint).replace(UPDATE_ENTITY_TOKEN, update_entity)
    return json.loads(raw)


class CommandFailed(Exception):
    pass


class Client:
    def __init__(self, ws):
        self.ws = ws
        self.last_id = 0

    def command(self, payload):
        self.last_id += 1
        message_id = self.last_id
        self.ws.send(json.dumps(dict(payload, id=message_id)))

        while True:
            message = json.loads(self.ws.recv())
            if message.get("id") != message_id or message.get("type") != "result":
                # Ignore events and results belonging to other commands.
                continue
            if not message.get("success"):
                error = message.get("error", {})
                raise CommandFailed(
                    "{0}: {1}".format(
                        error.get("code", "unknown"),
                        error.get("message", "no message"),
                    )
                )
            return message.get("result")


def authenticate(ws, token):
    greeting = json.loads(ws.recv())
    if greeting.get("type") != "auth_required":
        raise CommandFailed(
            "unexpected greeting from Home Assistant: {0}".format(greeting.get("type"))
        )

    ws.send(json.dumps({"type": "auth", "access_token": token}))
    reply = json.loads(ws.recv())
    if reply.get("type") != "auth_ok":
        raise CommandFailed(
            "authentication rejected: {0}".format(reply.get("message", reply.get("type")))
        )


def find_update_entity(client):
    try:
        entries = client.command({"type": "config/entity_registry/list"}) or []
    except CommandFailed as err:
        log("Entity registry lookup failed: {0}".format(err))
        entries = []
    for entry in entries:
        if entry.get("platform") == "hassio" and str(entry.get("unique_id", "")).endswith(UPDATE_UNIQUE_ID_SUFFIX):
            return entry["entity_id"]
    log("Update entity '*{0}' not found; using {1}.".format(UPDATE_UNIQUE_ID_SUFFIX, FALLBACK_UPDATE_ENTITY))
    return FALLBACK_UPDATE_ENTITY


def ensure_dashboard(client):
    dashboards = client.command({"type": "lovelace/dashboards/list"}) or []
    existing = next((d for d in dashboards if d.get("url_path") == URL_PATH), None)
    if existing:
        if existing.get("icon") != ICON and existing.get("id"):
            client.command({"type": "lovelace/dashboards/update", "dashboard_id": existing["id"], "icon": ICON})
            log("Updated the icon of dashboard '{0}'.".format(URL_PATH))
        return

    client.command(
        {
            "type": "lovelace/dashboards/create",
            "url_path": URL_PATH,
            "title": TITLE,
            "icon": ICON,
            "show_in_sidebar": True,
            "require_admin": False,
        }
    )
    log("Created dashboard '{0}'.".format(URL_PATH))


def main():
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        log("SUPERVISOR_TOKEN missing; cannot manage the dashboard.")
        return 1

    try:
        ws = create_connection(WS_URL, timeout=TIMEOUT)
    except Exception as err:  # noqa: BLE001 - any connection problem is non-fatal
        log("Could not connect to {0}: {1}".format(WS_URL, err))
        return 1

    try:
        authenticate(ws, token)
        client = Client(ws)
        config = load_config(find_update_entity(client))
        ensure_dashboard(client)
        client.command(
            {
                "type": "lovelace/config/save",
                "url_path": URL_PATH,
                "config": config,
            }
        )
        log("Saved '{0}' configuration.".format(TITLE))
    except Exception as err:  # noqa: BLE001 - never block MQTT ingest
        log("Dashboard setup failed: {0}".format(err))
        return 1
    finally:
        ws.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
