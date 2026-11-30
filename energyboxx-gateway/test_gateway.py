"""Plain-assert checks for gateway.py. Run: python3 test_gateway.py (needs paho-mqtt and websocket-client)."""

import base64
import json
import math

import gateway


def code(**data):
    raw = json.dumps(data).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def raises(fn, text):
    try:
        fn()
    except gateway.CodeError as err:
        assert text in str(err), err
    else:
        raise AssertionError("expected CodeError")


class FakeClient:
    def __init__(self):
        self.sent = []
        self.connected = True

    def publish(self, topic, payload, qos=0, retain=False):
        self.sent.append((topic, payload, qos, retain))
        return type("Info", (), {"rc": gateway.mqtt.MQTT_ERR_SUCCESS})()

    def is_connected(self):
        return self.connected


def sensor(entity_id, state, unit="kWh", device_class="energy"):
    return {
        "entity_id": entity_id,
        "state": state,
        "last_updated": "2026-11-26T10:00:00+00:00",
        "attributes": {"unit_of_measurement": unit, "device_class": device_class},
    }


def test_parse_code():
    conn = gateway.parse_code(code(v=1, user="u", **{"pass": "p"}, base="eb/prod/abc"))
    assert conn == {
        "host": "ess.grexxconnect.com",
        "port": 8883,
        "user": "u",
        "password": "p",
        "base": "eb/prod/abc",
    }
    assert gateway.parse_code(code(v=1, user="u", **{"pass": "p"}, base="a/b/c", host="h", port=1))["port"] == 1
    raises(lambda: gateway.parse_code(""), "no connection code")
    raises(lambda: gateway.parse_code("not-base64!"), "not valid")
    raises(lambda: gateway.parse_code(code(v=2, user="u", **{"pass": "p"}, base="a/b/c")), "version")
    raises(lambda: gateway.parse_code(code(v=1, user="u", base="a/b/c")), "incomplete")
    raises(lambda: gateway.parse_code(code(v=1, user="u", **{"pass": "p"}, base="a/b")), "base topic")
    raises(lambda: gateway.parse_code(code(v=1, user="u", **{"pass": "p"}, base="a/#/c")), "base topic")
    raises(lambda: gateway.parse_code(code(v=1, user="u", **{"pass": "p"}, base="a//c")), "base topic")
    raises(lambda: gateway.parse_code(code(v=1, user="u", **{"pass": "p"}, base="a/b/c", port="x")), "port")


def conn(base="a/b/c"):
    return {"host": "h", "port": 1, "user": "u", "password": "p", "base": base}


def home(options=None, use_dashboard=True, base="a/b/c"):
    h = gateway.Home(conn(base), options or {}, "Home", use_dashboard)
    h.client = FakeClient()
    return h


PREFS = {
    "energy_sources": [
        {"type": "grid", "stat_energy_from": "sensor.t1_in", "stat_energy_to": "sensor.t1_out",
         "power_config": {"stat_rate": "sensor.grid_power"}, "stat_cost": "sensor.cost", "cost_adjustment_day": 0},
        {"type": "grid", "stat_energy_from": "sensor.t2_in", "stat_energy_to": "sensor.t2_out", "cost_adjustment_day": 0},
        {"type": "grid", "stat_energy_from": "sensor.t3_in", "stat_energy_to": None, "cost_adjustment_day": 0},
        {"type": "solar", "stat_energy_from": "sensor.pv_kwh", "stat_rate": "sensor.pv_w"},
        {"type": "battery", "stat_energy_from": "sensor.b_out", "stat_energy_to": "sensor.b_in",
         "power_config": {"stat_rate_from": "sensor.b_dis", "stat_rate_to": "sensor.b_chg"}, "stat_soc": "sensor.b_soc"},
        {"type": "gas", "stat_energy_from": "sensor.gas"},
        {"type": "gas", "stat_energy_from": "sensor.gas2"},
        {"type": "water", "stat_energy_from": "sensor.water"},
    ],
    "device_consumption": [{"stat_consumption": "sensor.ev_kwh", "stat_rate": "sensor.ev_w"}],
}


def test_automap():
    assert sorted(gateway.automap(PREFS)) == sorted([
        ("electricityUsed1", "sensor.t1_in", None), ("electricityUsed2", "sensor.t2_in", None),
        ("electricityDelivered1", "sensor.t1_out", None), ("electricityDelivered2", "sensor.t2_out", None),
        ("currentPower", "sensor.grid_power", "pos"), ("currentPowerExport", "sensor.grid_power", "neg"),
        ("solarOut", "sensor.pv_w", None),
        ("batteryOut", "sensor.b_dis", None), ("batteryIn", "sensor.b_chg", None), ("batterySoc", "sensor.b_soc", None),
        ("gas", "sensor.gas", None),
    ]), "a third tariff, a second gas meter, water and devices are not mapped"

    legacy = {"energy_sources": [{
        "type": "grid", "flow_from": [{"stat_energy_from": "sensor.in1"}, {"stat_energy_from": "sensor.in2"}],
        "flow_to": [{"stat_energy_to": "sensor.out1"}],
        "power": [{"stat_rate": "sensor.gen", "power_config": {"stat_rate_inverted": "sensor.inv"}}],
    }, {"type": "battery", "stat_energy_from": "x", "stat_energy_to": "y", "stat_rate": "sensor.bat"}]}
    assert sorted(gateway.automap(legacy)) == sorted([
        ("electricityUsed1", "sensor.in1", None), ("electricityUsed2", "sensor.in2", None),
        ("electricityDelivered1", "sensor.out1", None),
        ("currentPower", "sensor.inv", "neg"), ("currentPowerExport", "sensor.inv", "pos"),
        ("batteryOut", "sensor.bat", "pos"), ("batteryIn", "sensor.bat", "neg"),
    ]), "legacy grid format, inverted grid power, signed battery power"

    external = {"energy_sources": [{"type": "grid", "stat_energy_from": "tibber:energy", "stat_energy_to": None}]}
    assert gateway.automap(external) == [], "external statistics are not entities"
    assert gateway.automap(None) == []


def test_transform():
    assert gateway.transform("-850", "pos") == "0.0"
    assert gateway.transform("-850", "neg") == "850.0"
    assert gateway.transform("12.5", "pos") == "12.5"
    assert gateway.transform("0", "neg") == "0.0", "no negative zero"


def test_manual_routes():
    routes, keys = gateway.manual_routes({
        "electricity_used": "sensor.a, sensor.b ,sensor.c", "ev_in": ["sensor.ev1", "sensor.ev2"],
        "heat_pump": " , ", "gas": None,
    })
    assert routes == [
        ("electricityUsed1", "sensor.a", None), ("electricityUsed2", "sensor.b", None),
        ("evIn", "sensor.ev1", None), ("evIn", "sensor.ev2", None),
    ]
    assert keys == {"electricityUsed1", "electricityUsed2", "evIn"}


def test_mapping_and_publish():
    h = home({"electricity_used": ["sensor.manual_in"]})
    states = {"sensor.grid_power": sensor("sensor.grid_power", "-850", "W", "power")}
    assert h.set_mapping(PREFS, states)
    assert h.mapping()["electricityUsed1"] == ["sensor.manual_in"], "options beat the energy dashboard"
    assert "electricityUsed2" not in h.mapping(), "overriding a tariff field takes over both tariffs"
    assert h.mapping()["currentPower"] == ["sensor.grid_power"]
    sent = {(t, p) for t, p, *_ in h.client.sent}
    assert ("a/b/c/energyboxx/currentPower/sensor.grid_power/state", "0.0") in sent, "mapping publishes known states"
    assert ("a/b/c/energyboxx/currentPowerExport/sensor.grid_power/state", "850.0") in sent
    assert ("a/b/c/energyboxx/currentPower/sensor.grid_power/unit_of_measurement", "W") in sent

    h.client.sent.clear()
    h.update(sensor("sensor.t1_out", "10"))
    assert h.client.sent == [
        ("a/b/c/energyboxx/electricityDelivered1/sensor.t1_out/unit_of_measurement", "kWh", 1, True),
        ("a/b/c/energyboxx/electricityDelivered1/sensor.t1_out/last_updated", "2026-11-26T10:00:00+00:00", 1, False),
        ("a/b/c/energyboxx/electricityDelivered1/sensor.t1_out/state", "10", 1, False),
    ]
    h.client.sent.clear()
    h.update(sensor("sensor.t1_out", "11"))
    assert [t for t, *_ in h.client.sent] == [
        "a/b/c/energyboxx/electricityDelivered1/sensor.t1_out/last_updated",
        "a/b/c/energyboxx/electricityDelivered1/sensor.t1_out/state",
    ], "unit is only sent when it changes"

    h.client.sent.clear()
    h.update(sensor("sensor.unmapped", "5"))
    h.update(sensor("sensor.t1_out", "unavailable"))
    assert h.client.sent == [] and "sensor.t1_out" not in h.latest, "unmapped and unavailable are not sent"

    h.client.sent.clear()
    h.resend_stale()
    assert h.client.sent == [], "fresh values are not resent"
    state, _ = h.latest["sensor.grid_power"]
    h.latest["sensor.grid_power"] = (state, -math.inf)
    h.resend_stale()
    assert len(h.client.sent) == 4 and h.client.sent[0][1] != state["last_updated"], "resend with a fresh timestamp"

    h.client.sent.clear()
    h.client.connected = False
    h.latest["sensor.grid_power"] = (state, -math.inf)
    h.resend_stale()
    assert h.client.sent == [], "nothing is queued while disconnected"
    h.client.connected = True
    h.resend_all = True
    h.resend_stale()
    assert h.client.sent[0][0].endswith("/unit_of_measurement"), "reconnect resends the unit"

    shared = home({"ev_in": ["sensor.ev"]}, use_dashboard=False)
    assert shared.set_mapping(PREFS, {}) and shared.mapping() == {"evIn": ["sensor.ev"]}, "homes list ignores the dashboard"
    assert not home().set_mapping(None, {}), "nothing mapped"


def test_review_fixes():
    h = home({"power": "sensor.p1_import_w"})
    h.set_mapping(PREFS, {})
    assert h.mapping().get("currentPower") == ["sensor.p1_import_w"] and "currentPowerExport" not in h.mapping(), \
        "overriding one side of a split power sensor takes over the pair"

    h = home()
    h.set_mapping(PREFS, {"sensor.t1_in": sensor("sensor.t1_in", "1")})
    h.client.sent.clear()
    h.set_mapping({"energy_sources": [{"type": "grid", "stat_energy_from": "sensor.t2_in"}]}, {})
    assert ("a/b/c/energyboxx/electricityUsed1/sensor.t1_in/unit_of_measurement", "", 1, True) in h.client.sent, \
        "a dropped mapping clears its retained unit"

    g = gateway.Gateway([home()], "token")
    gateway.handle_message(result(2, [sensor("sensor.t1_in", "7")]), g, {2: "states"})
    gateway.handle_message(result(3, PREFS), g, {3: "energy"})
    gateway.handle_message({"id": 4, "type": "result", "success": False, "error": {"code": "unknown_error"}}, g, {4: "energy"})
    assert g.homes[0].mapping()["electricityUsed1"] == ["sensor.t1_in"], "a transient get_prefs failure keeps the mapping"
    gateway.handle_message({"id": 5, "type": "result", "success": False, "error": {"code": "not_found"}}, g, {5: "energy"})
    assert g.homes[0].mapping() == {} and g.homes[0].warned_empty, "a removed energy dashboard does clear it"

    homes = gateway.load_homes({"homes": [{"code": code(v=1, user="u", **{"pass": "p"}, base="x/y/" + b)} for b in "12"]})
    assert homes[0].notification("empty") != homes[1].notification("empty") != homes[1].notification("rejected")


def result(message_id, data, success=True):
    return {"id": message_id, "type": "result", "success": success, "result": data}


def test_handle_message():
    g = gateway.Gateway([home({"electricity_used": ["sensor.x"]})], "token")
    gateway.handle_message(result(2, [sensor("sensor.x", "1")]), g, {2: "states"})
    assert "sensor.x" in g.homes[0].latest and "sensor.x" in g.inventory.sensors and g.inventory.loaded
    gateway.handle_message({"type": "event", "event": {"data": {"entity_id": "sensor.x", "new_state": None}}}, g, {})
    assert "sensor.x" not in g.homes[0].latest and "sensor.x" not in g.states

    g.update(sensor("sensor.gone", "1"))
    gateway.handle_message(result(5, []), g, {5: "states"})
    assert "sensor.gone" not in g.states and "sensor.gone" not in g.inventory.sensors, "missing from a snapshot"

    dash = gateway.Gateway([home()], "token")
    gateway.handle_message(result(2, [sensor("sensor.t1_in", "7")]), dash, {2: "states"})
    assert dash.homes[0].mapping() == {}, "no mapping before the energy dashboard arrives"
    assert not dash.homes[0].warned_empty, "no 'nothing mapped' warning before the energy dashboard arrives"
    gateway.handle_message(result(3, PREFS), dash, {3: "energy"})
    assert dash.homes[0].mapping()["electricityUsed1"] == ["sensor.t1_in"]
    assert ("a/b/c/energyboxx/electricityUsed1/sensor.t1_in/state", "7") in {(t, p) for t, p, *_ in dash.homes[0].client.sent}

    try:
        gateway.handle_message(result(1, None, success=False), g, {1: "subscribe"})
    except ConnectionError:
        pass
    else:
        raise AssertionError("a failed subscription reconnects")


def test_load_homes():
    c = code(v=1, user="u", **{"pass": "p"}, base="eb/prod/one")
    homes = gateway.load_homes({"connection_code": c})
    assert len(homes) == 1 and homes[0].use_dashboard and homes[0].label == "Home"
    homes = gateway.load_homes({"homes": [
        {"code": c, "ev_in": ["sensor.ev"]},
        {"code": code(v=1, user="u", **{"pass": "p"}, base="eb/prod/two")},
    ]})
    assert [h.label for h in homes] == ["Home 1", "Home 2"] and not any(h.use_dashboard for h in homes)
    assert homes[0].manual == [("evIn", "sensor.ev", None)]
    raises(lambda: gateway.load_homes({}), "no connection code")
    raises(lambda: gateway.load_homes({"connection_code": c, "homes": [{"code": "x"}]}), "Home 2: the connection code is not valid")
    raises(lambda: gateway.load_homes({"connection_code": c, "homes": [{"code": c}]}), "used twice")


def test_inventory():
    own = home()
    g = gateway.Gateway([own, home({"gas": ["sensor.g"]}, use_dashboard=False, base="a/b/d")], "token")
    requests = {3: "energy", 4: "entities", 5: "devices"}
    gateway.handle_message(result(2, [sensor("sensor.p1", "unavailable")]), g, {2: "states"})
    assert "sensor.p1" in g.inventory.sensors, "unavailable sensors stay listed"
    assert not g.inventory.ready()

    gateway.handle_message(result(3, None, success=False), g, requests)
    assert gateway.energy_sources({
        "energy_sources": [
            {"type": "grid", "flow_from": [{"stat_energy_from": "sensor.in", "stat_cost": "sensor.c",
                                            "entity_energy_price": "sensor.p"}], "cost_adjustment_day": 1},
            {"type": "battery", "stat_energy_from": "sensor.out", "stat_energy_to": "sensor.in2",
             "power_config": {"stat_rate": "sensor.bp"}},
        ],
        "device_consumption": [{"stat_consumption": "sensor.washer"}],
    }) == {"energy_sources": [
        {"type": "grid", "flow_from": [{"stat_energy_from": "sensor.in"}]},
        {"type": "battery", "stat_energy_from": "sensor.out", "stat_energy_to": "sensor.in2",
         "power_config": {"stat_rate": "sensor.bp"}},
    ]}, "costs, prices and devices are not shared"
    gateway.handle_message(result(4, [{"entity_id": "sensor.p1", "device_id": "d1"}]), g, requests)
    gateway.handle_message(
        result(5, [{"id": "d1", "name": "P1", "name_by_user": None, "manufacturer": "HW", "model": "P1"}]), g, requests,
    )
    assert g.inventory.ready() and not requests
    assert g.inventory.build(own) == {
        "v": 1, "energy": None, "mapping": {},
        "sensors": [{
            "entity_id": "sensor.p1", "name": None, "device_class": "energy", "state_class": None,
            "unit": "kWh", "device": {"name": "P1", "manufacturer": "HW", "model": "P1"},
        }],
    }
    assert g.inventory.build(g.homes[1]) == {"v": 1, "energy": None, "sensors": [], "mapping": {"gas": ["sensor.g"]}}, \
        "a shared Home Assistant only tells each home its own mapping"

    g.tick()
    topic, payload, qos, retain = own.client.sent[-1]
    assert (topic, qos, retain) == ("a/b/c/inventory", 1, True) and json.loads(payload)["generated_at"]
    assert g.homes[1].client.sent[-1][0] == "a/b/d/inventory"
    own.client.sent.clear()
    g.tick()
    assert own.client.sent == [], "unchanged inventory is not resent"
    own.resend_all = True
    g.tick()
    assert own.client.sent[-1][0] == "a/b/c/inventory", "reconnect resends the inventory"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
