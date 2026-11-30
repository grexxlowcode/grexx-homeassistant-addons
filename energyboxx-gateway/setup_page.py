"""Setup page behind Home Assistant ingress: connection codes and which sensor is which measurement."""

import json
import logging
import os
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import gateway as gw
import remote

PORT = int(os.environ.get("SETUP_PORT", "8099"))
SUPERVISOR_URL = os.environ.get("SUPERVISOR_URL", "http://supervisor")
OPTIONS_FILE = gw.OPTIONS_FILE
HERE = os.path.dirname(os.path.abspath(__file__))
PAGE_FILE = os.environ.get("SETUP_PAGE_FILE", os.path.join(HERE, "setup.html"))
ICON_FILE = os.path.join(HERE, "icon.png")
# Home Assistant's ingress proxy; nothing else may reach the page.
INGRESS_IP = os.environ.get("INGRESS_IP", "172.30.32.2")
RESTART_DELAY = 1

UNITS = {
    "energy": {"Wh", "kWh", "MWh"},
    "gas": {"m³", "ft³", "CCF"},
    "power": {"W", "kW"},
    "soc": {"%"},
}
# field: (label, unit kind, how many sensors; 0 = any number)
FIELDS = {
    "electricity_used": ("Electricity used from the grid (tariff 1, tariff 2)", "energy", 2),
    "electricity_delivered": ("Electricity returned to the grid (tariff 1, tariff 2)", "energy", 2),
    "gas": ("Gas", "gas", 1),
    "power": ("Power from the grid", "power", 1),
    "power_export": ("Power to the grid", "power", 1),
    "solar": ("Solar power", "power", 0),
    "battery_in": ("Battery charging", "power", 0),
    "battery_out": ("Battery discharging", "power", 0),
    "battery_soc": ("Battery charge level", "soc", 0),
    "ev_in": ("EV charging", "power", 0),
    "ev_out": ("EV discharging", "power", 0),
    "heat_pump": ("Heat pump", "power", 1),
}
KEY_FIELD = {key: field for field, keys in gw.FIELDS.items() for key in keys}

log = logging.getLogger("energyboxx_gateway")


def read_options():
    try:
        with open(OPTIONS_FILE) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def entities(value):
    items = value.split(",") if isinstance(value, str) else value or []
    return [e.strip() for e in items if isinstance(e, str) and e.strip()]


def saved_homes(options):
    """The homes as stored in the options, codes left out."""
    if (options.get("connection_code") or "").strip():
        entries = [(options, True)]
    else:
        entries = [(entry, False) for entry in options.get("homes") or []]
    return [
        {"code_set": bool((entry.get("connection_code" if single else "code") or "").strip()),
         "dashboard": single,
         "choices": {field: entities(entry.get(field)) for field in FIELDS}}
        for entry, single in entries
    ]


def dashboard_choices(prefs):
    result = {}
    for key, entity_id, _ in gw.automap(prefs):
        result.setdefault(KEY_FIELD[key], [])
        if entity_id not in result[KEY_FIELD[key]]:
            result[KEY_FIELD[key]].append(entity_id)
    return result


def sensors(states):
    result = {kind: [] for kind in UNITS}
    for state in sorted(states.values(), key=lambda s: s["entity_id"]):
        if not state["entity_id"].startswith("sensor."):
            continue
        attributes = state.get("attributes") or {}
        if "source_topic" in attributes:
            continue
        unit = attributes.get("unit_of_measurement")
        for kind, units in UNITS.items():
            if unit in units:
                result[kind].append({
                    "entity_id": state["entity_id"],
                    "name": attributes.get("friendly_name") or state["entity_id"],
                    "state": state.get("state"),
                    "unit": unit,
                })
    return result


def page_state(gateway, options, remote=None):
    community = gateway.community
    return {
        "status": {
            "homes": [{"label": h.label, "connected": bool(h.client and h.client.is_connected()),
                       "measurements": sum(len(v) for v in h.mapping().values()), "last_sent": h.last_sent}
                      for h in gateway.homes],
            "community": {"enabled": community is not None,
                          "sensors": len(community.values) if community else 0,
                          "last_message": community.last_message if community else None},
            "remote": remote.info() if remote else {"status": "off"},
            "now": time.time(),
        },
        "remote_code_set": bool((options.get("remote_access_code") or "").strip()),
        "remote_enabled": options.get("remote_access", True) is not False,
        "fields": [{"field": f, "label": label, "kind": kind, "max": n} for f, (label, kind, n) in FIELDS.items()],
        "homes": saved_homes(options),
        "dashboard": dashboard_choices(gateway.prefs),
        "dashboard_configured": bool(gateway.prefs),
        "sensors": sensors(dict(gateway.states)),
        "flip_power_result_kw": options.get("flip_power_result_kw", True),
        "connected": [home.client.is_connected() if home.client else False for home in gateway.homes],
    }


class SaveError(ValueError):
    pass


def build_options(current, request):
    """New add-on options from the page; an empty code field keeps the stored code of that home."""
    homes = request.get("homes") if isinstance(request, dict) else None
    if not isinstance(homes, list) or not all(isinstance(home, dict) for home in homes):
        raise SaveError("the request has no homes")
    single = (current.get("connection_code") or "").strip()
    stored = [single] if single else [entry.get("code") or "" for entry in current.get("homes") or []]
    entries = []
    for number, home in enumerate(homes, 1):
        code = (home.get("code") or "").strip()
        source = home.get("source")
        if not code and isinstance(source, int) and 0 <= source < len(stored):
            code = stored[source]
        if not code:
            raise SaveError("home {0} has no connection code".format(number))
        choices = home.get("choices") or {}
        entry = {"code": code}
        for field, (_, _, limit) in FIELDS.items():
            picked = [e for e in choices.get(field) or [] if isinstance(e, str) and e.startswith("sensor.")]
            if limit:
                picked = picked[:limit]
            if picked:
                entry[field] = ", ".join(picked)
        entries.append(entry)
    options = {key: current[key] for key in ("log_level",) if key in current}
    options["flip_power_result_kw"] = bool(request.get("flip_power_result_kw", True))
    options["remote_access"] = bool(request.get("remote_access", True))
    remote_code = (request.get("remote_access_code") or "").strip() or (current.get("remote_access_code") or "").strip()
    if remote_code and options["remote_access"]:
        try:
            remote.parse_access_code(remote_code)
        except gw.CodeError as err:
            raise SaveError("remote access: {0}".format(err)) from None
    options["remote_access_code"] = remote_code
    if len(entries) == 1:
        options.update({k: v for k, v in entries[0].items() if k != "code"}, connection_code=entries[0]["code"], homes=[])
    else:
        options.update(connection_code="", homes=entries)
    if not entries and not remote_code:
        raise SaveError("paste a connection code or a remote access code")
    if entries:
        try:
            gw.load_homes(options)
        except gw.CodeError as err:
            raise SaveError(str(err)) from None
    return options


def supervisor(path, payload=None):
    request = urllib.request.Request(
        SUPERVISOR_URL + path,
        data=None if payload is None else json.dumps(payload).encode(),
        headers={"Authorization": "Bearer " + os.environ.get("SUPERVISOR_TOKEN", ""), "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.loads(response.read() or b"{}")


def restart_later():
    time.sleep(RESTART_DELAY)
    try:
        supervisor("/addons/self/restart")
    except Exception as err:  # noqa: BLE001 - the saved options apply on the next start anyway
        log.warning("Could not restart the add-on: %s", err)


def make_handler(gateway, remote_access=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def allowed(self):
            if INGRESS_IP != "*" and self.client_address[0] != INGRESS_IP:
                self.send_error(403)
                return False
            return True

        def reply(self, status, body, content_type="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if not self.allowed():
                return
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                with open(PAGE_FILE, "rb") as handle:
                    self.reply(200, handle.read(), "text/html; charset=utf-8")
            elif path == "/api/state":
                self.reply(200, page_state(gateway, read_options(), remote_access))
            elif path == "/icon.png":
                with open(ICON_FILE, "rb") as handle:
                    self.reply(200, handle.read(), "image/png")
            else:
                self.send_error(404)

        def do_POST(self):
            if not self.allowed():
                return
            if self.path.split("?", 1)[0] != "/api/save":
                self.send_error(404)
                return
            try:
                length = max(0, min(int(self.headers.get("Content-Length") or 0), 256 * 1024))
                request = json.loads(self.rfile.read(length) or b"{}")
                options = build_options(read_options(), request)
                result = supervisor("/addons/self/options", {"options": options})
                if result.get("result") != "ok":
                    raise SaveError(result.get("message") or "the Supervisor refused the options")
            except (SaveError, ValueError) as err:
                self.reply(400, {"error": str(err)})
                return
            except Exception as err:  # noqa: BLE001 - shown on the page instead of a broken request
                log.warning("Saving the setup failed: %s", err)
                self.reply(502, {"error": "saving failed: {0}".format(err)})
                return
            log.info("Setup saved from the setup page; restarting.")
            self.reply(200, {"ok": True})
            threading.Thread(target=restart_later, daemon=True).start()

    return Handler


def start(gateway, remote_access=None):
    server = ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(gateway, remote_access))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("Setup page ready (Settings → Apps → Energyboxx → Open web UI).")
    return server
