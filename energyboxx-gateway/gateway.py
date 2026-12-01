#!/usr/bin/env python3
"""Connect Home Assistant to Energyboxx over one MQTT connection per home.

Up: the mapped energy measurements (from the Energy dashboard or the setup page) on
<base>/energyboxx/<key>/<entity_id>/{unit_of_measurement,last_updated,state}.
Down: the community's live data on energyboxx/<community key>/community/<field>, shown as sensor.<field>.
"""

import base64
import hashlib
import itertools
import json
import logging
import math
import os
import queue
import re
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone

import paho.mqtt.client as mqtt
from websocket import WebSocketTimeoutException, create_connection

OPTIONS_FILE = os.environ.get("OPTIONS_FILE", "/data/options.json")
WS_URL = os.environ.get("HA_WS_URL", "ws://supervisor/core/websocket")
API_URL = os.environ.get("HA_API_URL", "http://supervisor/core/api")
CA_FILE = os.environ.get("CA_FILE", "/app/ca.crt")

DEFAULT_HOST = "ess.grexxconnect.com"
DEFAULT_PORT = 8883
TUNNEL_SERVER = "ha.grexxconnect.com"
TUNNEL_PORT = 443
# The device gateway drops a home from live community power when its latest reading is older than 30s.
RESEND_AFTER = 20
HA_RETRY_DELAY = 10
HA_PING_AFTER = 10
# Resent values get a fresh timestamp, so stop once Home Assistant itself goes quiet.
HA_SILENCE_LIMIT = 20
NOTIFICATION_ID = "energyboxx_gateway"
PREFS_REFRESH = 15 * 60
COMMUNITY_UNITS = (("_kw", "kW", "power"), ("_price_eur", "€/kWh", None))
# Add-on option → Energyboxx measurement keys; tariff fields fill key 1 and 2 in order.
FIELDS = {
    "electricity_used": ("electricityUsed1", "electricityUsed2"),
    "electricity_delivered": ("electricityDelivered1", "electricityDelivered2"),
    "gas": ("gas",),
    "power": ("currentPower",),
    # Subtracted from power: currentPower is net grid power, negative while exporting.
    "power_export": ("currentPower",),
    "solar": ("solarOut",),
    "battery_in": ("batteryIn",),
    "battery_out": ("batteryOut",),
    "battery_soc": ("batterySoc",),
    "ev_in": ("evIn",),
    "ev_out": ("evOut",),
    "heat_pump": ("heatPumpIn",),
}

# Parts of currentPower: "+" adds a sensor, "-" subtracts it (export).
SUBTRACT_FIELDS = {"power_export"}

log = logging.getLogger("energyboxx_gateway")


class CodeError(ValueError):
    pass


def parse_remote(data):
    """The optional remote access part of a connection code: the tunnel home and its signed secret."""
    if data is None:
        return None
    if not isinstance(data, dict):
        raise CodeError("the connection code has an invalid remote access part")
    home, secret = data.get("home"), data.get("secret")
    # These end up in TOML and in a hostname, so allow only safe characters.
    if not (isinstance(home, str) and re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", home)
            and isinstance(secret, str) and re.fullmatch(r"[A-Za-z0-9_-]{16,}", secret)):
        raise CodeError("the connection code has an incomplete remote access part")
    server, port = data.get("server") or TUNNEL_SERVER, data.get("port") or TUNNEL_PORT
    if not (isinstance(server, str) and re.fullmatch(r"[A-Za-z0-9.-]+", server)
            and isinstance(port, int) and 1 <= port <= 65535):
        raise CodeError("the connection code has an invalid remote access server")
    return {"home": home, "secret": secret, "server": server, "port": port, "url": "https://{0}.{1}".format(home, server)}


def parse_code(code):
    code = (code or "").strip()
    if not code:
        raise CodeError("no connection code is set")
    try:
        data = json.loads(base64.urlsafe_b64decode(re.sub(r"\s", "", code) + "=" * (-len(re.sub(r"\s", "", code)) % 4)))
    except ValueError:
        raise CodeError("the connection code is not valid") from None
    if not isinstance(data, dict) or data.get("v") != 1:
        raise CodeError("this connection code version is not supported; update the add-on")
    if not all(isinstance(data.get(key), str) and data[key] for key in ("user", "pass", "base")):
        raise CodeError("the connection code is incomplete")
    segments = data["base"].split("/")
    if len(segments) != 3 or not all(segments) or any(c in data["base"] for c in "+#"):
        raise CodeError("the connection code has an invalid base topic")
    try:
        port = int(data.get("port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        raise CodeError("the connection code has an invalid port") from None
    if segments[2] == "community":
        raise CodeError("the connection code has an invalid base topic")
    return {
        "host": data.get("host") or DEFAULT_HOST,
        "port": port,
        "user": data["user"],
        "password": data["pass"],
        "base": data["base"],
        # base is energyboxx/<community key>/<home id>; the community's data lives next to the homes.
        "community": "/".join(segments[:2]),
        "remote": parse_remote(data.get("remote")),
    }


def is_number(value):
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def entity(statistic_id):
    """Energy dashboard statistic ids are entity ids, except external statistics (domain:name)."""
    if isinstance(statistic_id, str) and "." in statistic_id and ":" not in statistic_id:
        return statistic_id
    return None


def power_routes(source):
    """currentPower parts from the energy dashboard's grid power: net, positive while importing."""
    config = source.get("power_config") or {}
    if config.get("stat_rate_from") or config.get("stat_rate_to"):
        return [("currentPower", entity(config.get("stat_rate_from")), "+"), ("currentPower", entity(config.get("stat_rate_to")), "-")]
    if config.get("stat_rate_inverted"):
        return [("currentPower", entity(config["stat_rate_inverted"]), "-")]
    return [("currentPower", entity(config.get("stat_rate") or source.get("stat_rate")), "+")]


def automap(prefs):
    """Routes (key, entity_id, transform) from Home Assistant's energy dashboard."""
    routes, imports, exports = [], [], []
    grid_power = gas = False
    for source in (prefs or {}).get("energy_sources") or []:
        kind = source.get("type")
        if kind == "grid":
            if "flow_from" in source or "flow_to" in source:
                imports += [f.get("stat_energy_from") for f in source.get("flow_from") or []]
                exports += [f.get("stat_energy_to") for f in source.get("flow_to") or []]
                powers = source.get("power") or []
            else:
                imports.append(source.get("stat_energy_from"))
                exports.append(source.get("stat_energy_to"))
                powers = [source]
            for power in powers:
                if not grid_power and (power.get("power_config") or power.get("stat_rate")):
                    routes += power_routes(power)
                    grid_power = True
        elif kind == "solar":
            routes.append(("solarOut", entity(source.get("stat_energy_from")), None))
        elif kind == "battery":
            # Energy counters: the device gateway takes differences per quarter, so not the power sensors.
            routes.append(("batteryIn", entity(source.get("stat_energy_to")), None))
            routes.append(("batteryOut", entity(source.get("stat_energy_from")), None))
            routes.append(("batterySoc", entity(source.get("stat_soc")), None))
        elif kind == "gas" and not gas:
            routes.append(("gas", entity(source.get("stat_energy_from")), None))
            gas = True
    for field, flows in (("electricity_used", imports), ("electricity_delivered", exports)):
        flows = [e for e in map(entity, flows) if e]
        if len(flows) > len(FIELDS[field]):
            log.warning("The energy dashboard has %d %s sensors; only the first %d are sent.",
                        len(flows), field.replace("_", " "), len(FIELDS[field]))
        routes += [(key, e, None) for key, e in zip(FIELDS[field], flows)]
    return [route for route in routes if route[1]]


def manual_routes(options):
    """Routes from the add-on options, and the keys they take over from the energy dashboard."""
    routes, keys = [], set()
    for field, field_keys in FIELDS.items():
        value = options.get(field) or ""
        items = value.split(",") if isinstance(value, str) else value
        entities = [e.strip() for e in items if isinstance(e, str) and e.strip()]
        if not entities:
            continue
        keys.update(field_keys)
        if field_keys == ("currentPower",):
            routes += [("currentPower", e, "-" if field in SUBTRACT_FIELDS else "+") for e in entities]
        elif len(field_keys) > 1:
            if len(entities) > len(field_keys):
                log.warning("%s has %d sensors; only the first %d are sent.", field, len(entities), len(field_keys))
            routes += [(key, e, None) for key, e in zip(field_keys, entities)]
        else:
            routes += [(field_keys[0], e, None) for e in entities]
    return routes, keys


def watts(value, unit):
    return float(value) * (1000.0 if unit == "kW" else 1.0)


def now_iso():
    return datetime.now(timezone.utc).isoformat()


class Home:
    """One Energyboxx home: its own code, base topic, MQTT client and mapping."""

    def __init__(self, conn, options, label, use_dashboard, index=0):
        self.conn = conn
        self.index = index
        self.base = conn["base"]
        self.label = label
        self.use_dashboard = use_dashboard
        self.manual, self.manual_keys = manual_routes(options)
        self.client = None
        self.routes = {}
        self.units = {}
        self.latest = {}
        self.resend_all = False
        self.warned_empty = False
        self.last_sent = None
        self.power_values = {}

    def set_mapping(self, prefs, states):
        routes = list(self.manual)
        if self.use_dashboard:
            routes += [r for r in automap(prefs) if r[0] not in self.manual_keys]
        mapping = {}
        for key, entity_id, how in routes:
            if (key, how) not in mapping.setdefault(entity_id, []):
                mapping[entity_id].append((key, how))
        if mapping != self.routes:
            self.routes = mapping
            self.latest = {e: v for e, v in self.latest.items() if e in mapping}
            self.power_values = {}
            live = {self.root(key, e) for e, targets in mapping.items() for key, _ in targets}
            parts = self.power_parts()
            if parts:
                live.add(self.root("currentPower", parts[0][0]))
            for root in [r for r in self.units if r not in live]:
                # Clear the retained unit so the broker stops advertising a measurement that is no longer sent.
                self.client.publish(root + "/unit_of_measurement", "", qos=1, retain=True)
                del self.units[root]
            for key, entities in sorted(self.mapping().items()):
                log.info("%s: %s ← %s", self.label, key, ", ".join(entities))
            for entity_id in mapping:
                if entity_id in states:
                    self.update(states[entity_id])
        return bool(mapping)

    def notification(self, problem):
        return "{0}_{1}_{2}".format(NOTIFICATION_ID, self.index, problem)

    def root(self, key, entity_id):
        return "{0}/energyboxx/{1}/{2}".format(self.base, key, entity_id)

    def power_parts(self):
        """The sensors that make up currentPower, the adding ones first."""
        parts = [(e, how) for e, targets in self.routes.items() for key, how in targets if key == "currentPower"]
        return sorted(parts, key=lambda part: (part[1] != "+", part[0]))

    def mapping(self):
        result = {}
        for entity_id, targets in self.routes.items():
            for key, _ in targets:
                result.setdefault(key, []).append(entity_id)
        return {key: sorted(entities) for key, entities in result.items()}

    def update(self, state):
        entity_id = state["entity_id"]
        if entity_id not in self.routes:
            return
        unit = (state.get("attributes") or {}).get("unit_of_measurement")
        if is_number(state.get("state")) and unit:
            self.publish(state, state["last_updated"])
        else:
            self.power_values.pop(entity_id, None)
            if self.latest.pop(entity_id, None):
                log.info("%s: stopped sending %s (state: %s)", self.label, entity_id, state.get("state"))

    def forget(self, entity_id):
        self.latest.pop(entity_id, None)
        self.power_values.pop(entity_id, None)

    def publish(self, state, timestamp):
        entity_id = state["entity_id"]
        unit = state["attributes"]["unit_of_measurement"]
        for key, how in self.routes[entity_id]:
            if key == "currentPower":
                self.power_values[entity_id] = watts(state["state"], unit) * (-1 if how == "-" else 1)
                parts = self.power_parts()
                if all(part in self.power_values for part, _ in parts):
                    # One signed value, like the dongles: delivered minus returned.
                    net = sum(self.power_values[part] for part, _ in parts)
                    self.send(self.root(key, parts[0][0]), "W", timestamp, repr(net + 0.0), key, entity_id)
                continue
            self.send(self.root(key, entity_id), unit, timestamp, state["state"], key, entity_id)
        self.latest[entity_id] = (state, time.monotonic())
        self.last_sent = time.time()

    def send(self, root, unit, timestamp, value, key, entity_id):
        if self.units.get(root) != unit:
            info = self.client.publish(root + "/unit_of_measurement", unit, qos=1, retain=True)
            if info.rc == mqtt.MQTT_ERR_SUCCESS:
                self.units[root] = unit
        self.client.publish(root + "/last_updated", timestamp, qos=1)
        self.client.publish(root + "/state", value, qos=1)
        log.debug("%s: %s = %s %s (%s)", self.label, key, value, unit, entity_id)

    def resend_stale(self):
        if not self.client.is_connected():
            return
        cutoff = time.monotonic() - RESEND_AFTER
        if self.resend_all:
            # After a reconnect the broker may have lost its retained units.
            self.resend_all = False
            self.units.clear()
            cutoff = math.inf
        for state, sent_at in list(self.latest.values()):
            if sent_at <= cutoff:
                self.publish(state, now_iso())


class Community:
    """The community's live data as Home Assistant sensors, restored after a Home Assistant restart."""

    def __init__(self, token, flip):
        self.token = token
        self.flip = flip
        self.values = {}
        self.outbox = queue.Queue()
        self.receiving = False
        self.last_message = None
        threading.Thread(target=self.deliver, daemon=True).start()

    def on_message(self, topic, payload):
        field = "_".join(topic.split("/")[3:])
        entity_id = "sensor." + re.sub(r"[^a-z0-9_]", "", field.lower())
        # Only community_* names, so a field can never overwrite one of the user's own entities.
        if not entity_id.startswith("sensor.community_"):
            log.debug("Ignoring community topic %s", topic)
            return
        value = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else str(payload)
        if self.flip and entity_id == "sensor.community_power_result_kw" and is_number(value):
            value = repr(-float(value) + 0.0)
        attributes = {"friendly_name": field.replace("_", " "), "source_topic": topic}
        if is_number(value):
            attributes["state_class"] = "measurement"
            for suffix, unit, device_class in COMMUNITY_UNITS:
                if field.endswith(suffix):
                    attributes["unit_of_measurement"] = unit
                    if device_class:
                        attributes["device_class"] = device_class
        if not self.receiving:
            self.receiving = True
            log.info("Receiving community data.")
        self.values[entity_id] = {"state": value, "attributes": attributes}
        self.last_message = time.time()
        self.outbox.put(entity_id)

    def restore(self):
        for entity_id in list(self.values):
            self.outbox.put(entity_id)

    def deliver(self):
        # One worker keeps the order and keeps slow HA API calls off the MQTT network thread.
        while True:
            entity_id = self.outbox.get()
            body = self.values.get(entity_id)
            if body:
                set_state(self.token, entity_id, body)


class Gateway:
    """All homes this Home Assistant serves, the latest state per entity and the Energy dashboard."""

    def __init__(self, homes, token, community=None):
        self.homes = homes
        self.token = token
        self.community = community
        self.states = {}
        self.prefs = None
        self.prefs_known = False
        self.loaded = False
        self.mapped = False

    def update(self, state):
        self.states[state["entity_id"]] = state
        for home in self.homes:
            home.update(state)

    def forget(self, entity_id):
        self.states.pop(entity_id, None)
        for home in self.homes:
            home.forget(entity_id)

    def remap(self):
        prefs = self.prefs
        dashboard_known = self.prefs_known
        for home in self.homes:
            if home.set_mapping(prefs, self.states):
                if home.warned_empty:
                    home.warned_empty = False
                    dismiss(self.token, home.notification("empty"))
            elif (dashboard_known or not home.use_dashboard) and not home.warned_empty:
                home.warned_empty = True
                log.warning("%s: no measurements are mapped.", home.label)
                how = ("set up the Energy dashboard in Home Assistant (Settings → Dashboards → Energy), or fill in "
                       "the sensors in the add-on's Configuration tab" if home.use_dashboard else
                       "fill in its sensors under homes in the add-on's Configuration tab")
                notify(self.token, "{0}: nothing is sent to Energyboxx yet. To fix this, {1}.".format(home.label, how),
                       home.notification("empty"))
        self.mapped = True

    def tick(self):
        for home in self.homes:
            home.resend_stale()


def call_service(token, service, payload):
    request = urllib.request.Request(
        "{0}/services/persistent_notification/{1}".format(API_URL, service),
        data=json.dumps(payload).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        urllib.request.urlopen(request, timeout=10).close()
    except Exception as err:  # noqa: BLE001 - a notification must never stop publishing
        log.warning("Could not update the Home Assistant notification: %s", err)


def set_state(token, entity_id, body):
    request = urllib.request.Request(
        "{0}/states/{1}".format(API_URL, entity_id),
        data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        urllib.request.urlopen(request, timeout=10).close()
    except Exception as err:  # noqa: BLE001 - a missed update is repaired by the next message or restore
        log.warning("Could not set %s in Home Assistant: %s", entity_id, err)


def call_service_async(token, service, payload):
    # Runs off the paho network thread so a slow HA API cannot stall MQTT keepalives.
    threading.Thread(target=call_service, args=(token, service, payload), daemon=True).start()


def notify(token, message, notification_id=NOTIFICATION_ID):
    call_service_async(
        token,
        "create",
        {"notification_id": notification_id, "title": "Energyboxx", "message": message},
    )


def dismiss(token, notification_id=NOTIFICATION_ID):
    call_service_async(token, "dismiss", {"notification_id": notification_id})


def make_client(home, token, community=None):
    conn = home.conn
    client_id = "energyboxx-gateway-" + hashlib.sha256(conn["base"].encode()).hexdigest()[:12]
    client = mqtt.Client(client_id=client_id, clean_session=True)
    client.username_pw_set(conn["user"], conn["password"])
    client.tls_set(ca_certs=CA_FILE)
    client.reconnect_delay_set(min_delay=1, max_delay=60)
    # Bounds memory during a long broker outage; the resend loop refills the latest values.
    client.max_queued_messages_set(1000)
    rejected = [False]

    def on_connect(_client, _userdata, _flags, rc):
        if rc == 0:
            log.info("%s: connected to %s:%s", home.label, conn["host"], conn["port"])
            if rejected[0]:
                dismiss(token, home.notification("rejected"))
            rejected[0] = False
            home.resend_all = True
            # 0.2/0.3 published a retained inventory here; clear it so nothing reads a stale one.
            client.publish(conn["base"] + "/inventory", "", qos=1, retain=True)
            if community:
                client.subscribe(conn["community"] + "/community/#", qos=1)
        elif rc in (4, 5):
            log.error("%s: broker rejected the connection code (rc=%s)", home.label, rc)
            if rejected[0]:
                return
            rejected[0] = True
            notify(
                token,
                "{0}: the Energyboxx broker rejected the connection code. Generate a new code on the Energyboxx "
                "platform and paste it in the add-on's Configuration tab.".format(home.label),
                home.notification("rejected"),
            )
        else:
            log.error("%s: broker refused the connection (rc=%s)", home.label, rc)

    def on_disconnect(_client, _userdata, rc):
        if rc != 0:
            log.warning("%s: disconnected from the broker (rc=%s); reconnecting.", home.label, rc)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    if community:
        client.on_message = lambda _client, _userdata, msg: community.on_message(msg.topic, msg.payload)
    return client


def authenticate(ws, token):
    if json.loads(ws.recv()).get("type") != "auth_required":
        raise ConnectionError("unexpected greeting from Home Assistant")
    ws.send(json.dumps({"type": "auth", "access_token": token}))
    reply = json.loads(ws.recv())
    if reply.get("type") != "auth_ok":
        raise ConnectionError("Home Assistant rejected the token: {0}".format(reply.get("message")))


def run_home_assistant(token, gateway):
    ws = create_connection(WS_URL, timeout=30)
    try:
        authenticate(ws, token)
        ids = itertools.count(1)
        requests = {}

        def send(kind, command, **fields):
            message_id = next(ids)
            if kind:
                requests[message_id] = kind
            ws.send(json.dumps(dict(fields, id=message_id, type=command)))

        send("subscribe", "subscribe_events", event_type="state_changed")
        send("states", "get_states")
        ws.settimeout(2)
        log.info("Connected to Home Assistant.")
        if gateway.community:
            gateway.community.restore()
        last_received = last_ping = time.monotonic()
        last_prefs = -math.inf
        while True:
            try:
                message = json.loads(ws.recv())
                last_received = time.monotonic()
            except WebSocketTimeoutException:
                message = None
            if message:
                handle_message(message, gateway, requests)
            idle = time.monotonic() - last_received
            if idle > HA_SILENCE_LIMIT:
                raise ConnectionError("Home Assistant stopped responding")
            if idle > HA_PING_AFTER and time.monotonic() - last_ping > HA_PING_AFTER:
                send(None, "ping")
                last_ping = time.monotonic()
            if time.monotonic() - last_prefs > PREFS_REFRESH:
                send("energy", "energy/get_prefs")
                last_prefs = time.monotonic()
            gateway.tick()
    finally:
        ws.close()


def handle_message(message, gateway, requests):
    if message.get("type") == "result":
        kind = requests.pop(message.get("id"), None)
        if kind == "energy":
            error = message.get("error") or {}
            # energy/get_prefs answers not_found when the energy dashboard was never set up.
            not_set_up = error.get("code") == "not_found"
            if not message.get("success"):
                (log.debug if not_set_up else log.warning)("No energy dashboard from Home Assistant: %s", error)
            # A transient failure keeps the last known dashboard.
            if message.get("success") or not_set_up or not gateway.prefs_known:
                gateway.prefs = message.get("result") if message.get("success") else None
                gateway.prefs_known = True
                if gateway.loaded:
                    gateway.remap()
            return
        if not message.get("success"):
            raise ConnectionError("Home Assistant command failed: {0}".format(message.get("error")))
        if kind == "states":
            states = message.get("result") or []
            for state in states:
                gateway.update(state)
            gateway.loaded = True
            # Entities removed while disconnected never sent a state_changed event.
            for entity_id in set(gateway.states) - {s["entity_id"] for s in states}:
                gateway.forget(entity_id)
            if gateway.prefs_known or not gateway.mapped:
                gateway.remap()
    elif message.get("type") == "event":
        data = message["event"]["data"]
        if data.get("new_state") is None:
            gateway.forget(data["entity_id"])
        else:
            gateway.update(data["new_state"])


def create_dashboard(options):
    import create_dashboard as dashboard
    os.environ["FLIP_POWER_RESULT_KW"] = "true" if options.get("flip_power_result_kw", True) else "false"
    dashboard.main()


def load_homes(options):
    """The single connection_code maps from the energy dashboard; each entry under homes is mapped by hand."""
    entries = []
    if (options.get("connection_code") or "").strip():
        entries.append((options.get("connection_code"), options, True))
    for entry in options.get("homes") or []:
        entries.append((entry.get("code"), entry, False))
    if not entries:
        raise CodeError("no connection code is set")
    homes = []
    for index, (code, home_options, use_dashboard) in enumerate(entries):
        label = "Home" if len(entries) == 1 else "Home {0}".format(index + 1)
        try:
            conn = parse_code(code)
        except CodeError as err:
            raise CodeError("{0}: {1}".format(label, err)) from None
        homes.append(Home(conn, home_options, label, use_dashboard, index))
    if len({home.base for home in homes}) < len(homes):
        raise CodeError("the same connection code is used twice")
    return homes


def main():
    try:
        with open(OPTIONS_FILE) as handle:
            options = json.load(handle)
    except (OSError, ValueError) as err:
        print("Cannot read {0}: {1}".format(OPTIONS_FILE, err), flush=True)
        return 1

    logging.basicConfig(
        level=getattr(logging, str(options.get("log_level") or "info").upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )

    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        log.error("SUPERVISOR_TOKEN missing; cannot reach Home Assistant.")
        return 1

    try:
        homes = load_homes(options)
    except CodeError as err:
        # Keep running without homes so the setup page can fix it.
        homes = []
        log.warning("Not sending measurements: %s. Open the add-on's setup page to set it up.", err)
        notify(token, "Energyboxx is not connected: {0}. Open the add-on's setup page "
               "(Settings → Apps → Energyboxx → Open web UI) to set it up.".format(err))
    else:
        dismiss(token)

    communities = [home for home in homes if home.conn["community"]]
    community = Community(token, options.get("flip_power_result_kw", True)) if communities else None
    if len({home.conn["community"] for home in communities}) > 1:
        log.warning("These homes are in different communities; only the community of %s is shown.", communities[0].label)
    for home in homes:
        home.client = make_client(home, token, community if communities and home is communities[0] else None)
        log.info("%s: connecting to %s:%s", home.label, home.conn["host"], home.conn["port"])
        home.client.connect_async(home.conn["host"], home.conn["port"], keepalive=60)
        home.client.loop_start()
    gateway = Gateway(homes, token, community)
    if community:
        threading.Thread(target=create_dashboard, args=(options,), daemon=True).start()
    import remote
    import setup_page
    setup_page.start(gateway, remote.start(homes, options, token))

    while True:
        try:
            run_home_assistant(token, gateway)
        except Exception as err:  # noqa: BLE001 - keep publishing after any HA hiccup
            log.warning("Home Assistant connection lost (%s); retrying in %ss.", err, HA_RETRY_DELAY)
        time.sleep(HA_RETRY_DELAY)


if __name__ == "__main__":
    sys.exit(main())
