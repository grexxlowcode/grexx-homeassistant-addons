#!/usr/bin/env python3
"""Publish mapped Home Assistant energy measurements to the Energyboxx broker.

The add-on decides which sensor is which Energyboxx measurement (from Home
Assistant's energy dashboard, or from the add-on options) and publishes only those:
<base>/energyboxx/<key>/<entity_id>/{unit_of_measurement,last_updated,state}
plus a retained <base>/inventory that the platform's onboarding page reads.
"""

import base64
import hashlib
import itertools
import json
import logging
import math
import os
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
DEVICE_CLASSES = {"energy", "power", "gas", "battery"}
# The device gateway drops a home from live community power when its latest reading is older than 30s.
RESEND_AFTER = 20
HA_RETRY_DELAY = 10
HA_PING_AFTER = 10
# Resent values get a fresh timestamp, so stop once Home Assistant itself goes quiet.
HA_SILENCE_LIMIT = 20
NOTIFICATION_ID = "energyboxx_gateway"
INVENTORY_REFRESH = 15 * 60
INVENTORY_REQUESTS = {
    "energy": "energy/get_prefs",
    "entities": "config/entity_registry/list",
    "devices": "config/device_registry/list",
}
# Add-on option → Energyboxx measurement keys; tariff fields fill key 1 and 2 in order.
FIELDS = {
    "electricity_used": ("electricityUsed1", "electricityUsed2"),
    "electricity_delivered": ("electricityDelivered1", "electricityDelivered2"),
    "gas": ("gas",),
    "power": ("currentPower",),
    "power_export": ("currentPowerExport",),
    "solar": ("solarOut",),
    "battery_in": ("batteryIn",),
    "battery_out": ("batteryOut",),
    "battery_soc": ("batterySoc",),
    "ev_in": ("evIn",),
    "ev_out": ("evOut",),
    "heat_pump": ("heatPumpIn",),
}

# One sensor split into both directions, so overriding either side takes over the pair.
PAIRS = ({"power", "power_export"}, {"battery_in", "battery_out"})

log = logging.getLogger("energyboxx_gateway")


class CodeError(ValueError):
    pass


def parse_code(code):
    code = (code or "").strip()
    if not code:
        raise CodeError("no connection code is set")
    try:
        data = json.loads(base64.urlsafe_b64decode(code + "=" * (-len(code) % 4)))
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
    return {
        "host": data.get("host") or DEFAULT_HOST,
        "port": port,
        "user": data["user"],
        "password": data["pass"],
        "base": data["base"],
    }


def is_number(value):
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def is_candidate(state):
    attributes = state.get("attributes") or {}
    return (
        state["entity_id"].startswith("sensor.")
        and attributes.get("device_class") in DEVICE_CLASSES
        and bool(attributes.get("unit_of_measurement"))
    )


def entity(statistic_id):
    """Energy dashboard statistic ids are entity ids, except external statistics (domain:name)."""
    if isinstance(statistic_id, str) and "." in statistic_id and ":" not in statistic_id:
        return statistic_id
    return None


def power_routes(source, out_key, in_key):
    """Routes for an energy-dashboard power sensor: positive flows to out_key, negative to in_key."""
    config = source.get("power_config") or {}
    if config.get("stat_rate_from") or config.get("stat_rate_to"):
        return [(out_key, entity(config.get("stat_rate_from")), None), (in_key, entity(config.get("stat_rate_to")), None)]
    if config.get("stat_rate_inverted"):
        signed, flip = config["stat_rate_inverted"], True
    else:
        signed, flip = config.get("stat_rate") or source.get("stat_rate"), False
    return [(out_key, entity(signed), "neg" if flip else "pos"), (in_key, entity(signed), "pos" if flip else "neg")]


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
                    routes += power_routes(power, "currentPower", "currentPowerExport")
                    grid_power = True
        elif kind == "solar":
            routes.append(("solarOut", entity(source.get("stat_rate")), None))
        elif kind == "battery":
            if source.get("power_config") or source.get("stat_rate"):
                routes += power_routes(source, "batteryOut", "batteryIn")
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
        for pair in PAIRS:
            if field in pair:
                keys.update(key for other in pair for key in FIELDS[other])
        if len(field_keys) > 1:
            if len(entities) > len(field_keys):
                log.warning("%s has %d sensors; only the first %d are sent.", field, len(entities), len(field_keys))
            routes += [(key, e, None) for key, e in zip(field_keys, entities)]
        else:
            routes += [(field_keys[0], e, None) for e in entities]
    return routes, keys


def transform(value, how):
    value = float(value)
    if how == "pos":
        value = max(value, 0.0)
    elif how == "neg":
        value = max(-value, 0.0)
    return repr(value + 0.0)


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
        self.inventory_sent = None
        self.warned_empty = False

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
            live = {self.root(key, e) for e, targets in mapping.items() for key, _ in targets}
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
        elif self.latest.pop(entity_id, None):
            log.info("%s: stopped sending %s (state: %s)", self.label, entity_id, state.get("state"))

    def forget(self, entity_id):
        self.latest.pop(entity_id, None)

    def publish(self, state, timestamp):
        entity_id = state["entity_id"]
        unit = state["attributes"]["unit_of_measurement"]
        for key, how in self.routes[entity_id]:
            root = self.root(key, entity_id)
            value = state["state"] if how is None else transform(state["state"], how)
            if self.units.get(root) != unit:
                info = self.client.publish(root + "/unit_of_measurement", unit, qos=1, retain=True)
                if info.rc == mqtt.MQTT_ERR_SUCCESS:
                    self.units[root] = unit
            self.client.publish(root + "/last_updated", timestamp, qos=1)
            self.client.publish(root + "/state", value, qos=1)
            log.debug("%s: %s = %s %s (%s)", self.label, key, value, unit, entity_id)
        self.latest[entity_id] = (state, time.monotonic())

    def resend_stale(self):
        if not self.client.is_connected():
            return
        cutoff = time.monotonic() - RESEND_AFTER
        if self.resend_all:
            # After a reconnect the broker may have lost its retained units.
            self.resend_all = False
            self.units.clear()
            self.inventory_sent = None
            cutoff = math.inf
        for state, sent_at in list(self.latest.values()):
            if sent_at <= cutoff:
                self.publish(state, now_iso())

    def publish_inventory(self, inventory):
        if inventory == self.inventory_sent or not self.client.is_connected():
            return
        payload = json.dumps(dict(inventory, generated_at=now_iso()), sort_keys=True)
        rc = self.client.publish(self.base + "/inventory", payload, qos=1, retain=True).rc
        # NO_CONN still queues the message; a reconnect clears inventory_sent anyway.
        if rc in (mqtt.MQTT_ERR_SUCCESS, mqtt.MQTT_ERR_NO_CONN):
            self.inventory_sent = inventory
            log.info("%s: sent inventory (%d mapped measurements).", self.label, len(inventory["mapping"]))


def energy_sources(prefs):
    """Only the sensor choices per source; costs, prices and per-device consumption stay home."""
    if not prefs:
        return None

    def keep(item):
        kept = {k: v for k, v in item.items() if k == "type" or (k.startswith("stat_") and k != "stat_cost")}
        if isinstance(item.get("power_config"), dict):
            kept["power_config"] = keep(item["power_config"])
        return kept

    sources = []
    for source in prefs.get("energy_sources") or []:
        entry = keep(source)
        for flow in ("flow_from", "flow_to", "power"):
            if flow in source:
                entry[flow] = [keep(item) for item in source[flow]]
        sources.append(entry)
    return {"energy_sources": sources}


class Inventory:
    """Candidate sensors (also unavailable ones), their devices and the energy dashboard setup."""

    def __init__(self):
        self.sensors = {}
        self.parts = {}
        self.loaded = False

    def track(self, state):
        if not is_candidate(state):
            self.forget(state["entity_id"])
            return
        attributes = state["attributes"]
        self.sensors[state["entity_id"]] = {
            "name": attributes.get("friendly_name"),
            "device_class": attributes.get("device_class"),
            "state_class": attributes.get("state_class"),
            "unit": attributes.get("unit_of_measurement"),
        }

    def forget(self, entity_id):
        self.sensors.pop(entity_id, None)

    def ready(self):
        return self.loaded and all(kind in self.parts for kind in INVENTORY_REQUESTS)

    def build(self, home):
        """The full sensor list only for a home that owns this Home Assistant; shared ones get their mapping."""
        if not home.use_dashboard:
            return {"v": 1, "energy": None, "sensors": [], "mapping": home.mapping()}
        devices = {device["id"]: device for device in self.parts["devices"] or []}
        device_ids = {entry["entity_id"]: entry.get("device_id") for entry in self.parts["entities"] or []}
        sensors = []
        for entity_id, info in sorted(self.sensors.items()):
            device = devices.get(device_ids.get(entity_id))
            if device:
                device = {
                    "name": device.get("name_by_user") or device.get("name"),
                    "manufacturer": device.get("manufacturer"),
                    "model": device.get("model"),
                }
            sensors.append(dict(info, entity_id=entity_id, device=device))
        return {"v": 1, "energy": energy_sources(self.parts["energy"]), "sensors": sensors, "mapping": home.mapping()}


class Gateway:
    """All homes this Home Assistant serves, the latest state per entity, and the shared inventory."""

    def __init__(self, homes, token):
        self.homes = homes
        self.token = token
        self.states = {}
        self.inventory = Inventory()
        self.mapped = False

    def update(self, state):
        self.states[state["entity_id"]] = state
        self.inventory.track(state)
        for home in self.homes:
            home.update(state)

    def forget(self, entity_id):
        self.states.pop(entity_id, None)
        self.inventory.forget(entity_id)
        for home in self.homes:
            home.forget(entity_id)

    def remap(self):
        prefs = self.inventory.parts.get("energy")
        dashboard_known = "energy" in self.inventory.parts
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
            if self.inventory.ready():
                home.publish_inventory(self.inventory.build(home))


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


def call_service_async(token, service, payload):
    # Runs off the paho network thread so a slow HA API cannot stall MQTT keepalives.
    threading.Thread(target=call_service, args=(token, service, payload), daemon=True).start()


def notify(token, message, notification_id=NOTIFICATION_ID):
    call_service_async(
        token,
        "create",
        {"notification_id": notification_id, "title": "Energyboxx Gateway", "message": message},
    )


def dismiss(token, notification_id=NOTIFICATION_ID):
    call_service_async(token, "dismiss", {"notification_id": notification_id})


def make_client(home, token):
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
        last_received = last_ping = time.monotonic()
        last_inventory = -math.inf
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
            if time.monotonic() - last_inventory > INVENTORY_REFRESH:
                for kind, command in INVENTORY_REQUESTS.items():
                    send(kind, command)
                last_inventory = time.monotonic()
            gateway.tick()
    finally:
        ws.close()


def not_set_up_or_first(kind, error, inventory):
    """A failed request only replaces earlier data when the energy dashboard is really not set up."""
    return (kind == "energy" and error.get("code") == "not_found") or kind not in inventory.parts


def handle_message(message, gateway, requests):
    inventory = gateway.inventory
    if message.get("type") == "result":
        kind = requests.pop(message.get("id"), None)
        if kind in INVENTORY_REQUESTS:
            error = message.get("error") or {}
            if not message.get("success"):
                # energy/get_prefs answers not_found when the energy dashboard was never set up.
                not_set_up = kind == "energy" and error.get("code") == "not_found"
                (log.debug if not_set_up else log.warning)("No %s from Home Assistant: %s", kind, error)
            if message.get("success") or not_set_up_or_first(kind, error, inventory):
                inventory.parts[kind] = message.get("result") if message.get("success") else None
                if kind == "energy" and inventory.loaded:
                    gateway.remap()
            return
        if not message.get("success"):
            raise ConnectionError("Home Assistant command failed: {0}".format(message.get("error")))
        if kind == "states":
            states = message.get("result") or []
            for state in states:
                gateway.update(state)
            inventory.loaded = True
            # Entities removed while disconnected never sent a state_changed event.
            for entity_id in set(gateway.states) - {s["entity_id"] for s in states}:
                gateway.forget(entity_id)
            if "energy" in inventory.parts or not gateway.mapped:
                gateway.remap()
    elif message.get("type") == "event":
        data = message["event"]["data"]
        if data.get("new_state") is None:
            gateway.forget(data["entity_id"])
        else:
            gateway.update(data["new_state"])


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
        log.error("Connection code problem: %s", err)
        notify(
            token,
            "The Energyboxx Gateway cannot start: {0}. Copy the connection code from the Energyboxx "
            "platform into the add-on's Configuration tab, then start the add-on again.".format(err),
        )
        return 1

    for home in homes:
        home.client = make_client(home, token)
        log.info("%s: connecting to %s:%s", home.label, home.conn["host"], home.conn["port"])
        home.client.connect_async(home.conn["host"], home.conn["port"], keepalive=60)
        home.client.loop_start()
    dismiss(token)
    gateway = Gateway(homes, token)

    while True:
        try:
            run_home_assistant(token, gateway)
        except Exception as err:  # noqa: BLE001 - keep publishing after any HA hiccup
            log.warning("Home Assistant connection lost (%s); retrying in %ss.", err, HA_RETRY_DELAY)
        time.sleep(HA_RETRY_DELAY)


if __name__ == "__main__":
    sys.exit(main())
