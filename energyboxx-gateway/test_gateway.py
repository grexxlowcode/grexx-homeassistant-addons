"""Plain-assert checks for gateway.py. Run: python3 test_gateway.py (needs paho-mqtt and websocket-client)."""

import base64
import json
import math
import os
import time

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
        "community": "eb/prod",
        "remote": None,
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
    assert gateway.parse_code(code(v=1, user="u", **{"pass": "p"}, base="energyboxx/sken/abc"))["community"] == "energyboxx/sken", \
        "the community comes from the base topic"
    raises(lambda: gateway.parse_code(code(v=1, user="u", **{"pass": "p"}, base="energyboxx/sken/community")), "base topic")
    std = base64.b64encode(json.dumps({"v": 1, "user": "u?>>", "pass": "p~~?", "base": "a/b/c"}).encode()).decode()
    assert gateway.parse_code(std)["user"] == "u?>>", "standard base64 from the studio is accepted"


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
        ("currentPower", "sensor.grid_power", "+"),
        ("solarOut", "sensor.pv_kwh", None),
        ("batteryOut", "sensor.b_out", None), ("batteryIn", "sensor.b_in", None), ("batterySoc", "sensor.b_soc", None),
        ("gas", "sensor.gas", None),
    ]), "energy counters for solar and battery; a third tariff, a second gas meter, water and devices are not mapped"

    legacy = {"energy_sources": [{
        "type": "grid", "flow_from": [{"stat_energy_from": "sensor.in1"}, {"stat_energy_from": "sensor.in2"}],
        "flow_to": [{"stat_energy_to": "sensor.out1"}],
        "power": [{"stat_rate": "sensor.gen", "power_config": {"stat_rate_inverted": "sensor.inv"}}],
    }, {"type": "battery", "stat_energy_from": "sensor.b_out", "stat_energy_to": "sensor.b_in", "stat_rate": "sensor.bat"}]}
    assert sorted(gateway.automap(legacy)) == sorted([
        ("electricityUsed1", "sensor.in1", None), ("electricityUsed2", "sensor.in2", None),
        ("electricityDelivered1", "sensor.out1", None),
        ("currentPower", "sensor.inv", "-"),
        ("batteryOut", "sensor.b_out", None), ("batteryIn", "sensor.b_in", None),
    ]), "legacy grid format, inverted grid power; battery power is ignored in favour of its energy counters"

    external = {"energy_sources": [{"type": "grid", "stat_energy_from": "tibber:energy", "stat_energy_to": None}]}
    assert gateway.automap(external) == [], "external statistics are not entities"
    assert gateway.automap(None) == []


def test_net_power():
    two = {"energy_sources": [{"type": "grid", "stat_energy_from": "sensor.in", "stat_energy_to": None,
                               "power_config": {"stat_rate_from": "sensor.p_in", "stat_rate_to": "sensor.p_out"}}]}
    assert sorted(gateway.automap(two)) == [("currentPower", "sensor.p_in", "+"), ("currentPower", "sensor.p_out", "-"),
                                            ("electricityUsed1", "sensor.in", None)]
    h = home()
    h.set_mapping(two, {})
    h.update(sensor("sensor.p_in", "1.2", "kW", "power"))
    assert not [t for t, *_ in h.client.sent if "/currentPower/" in t], "waits until both parts are known"
    h.update(sensor("sensor.p_out", "2000", "W", "power"))
    sent = {t: p for t, p, *_ in h.client.sent}
    assert sent["a/b/c/energyboxx/currentPower/sensor.p_in/state"] == "-800.0", "import minus export, in W"
    assert sent["a/b/c/energyboxx/currentPower/sensor.p_in/unit_of_measurement"] == "W"
    assert not any("currentPowerExport" in t for t in sent), "no separate export key any more"
    h.update(sensor("sensor.p_out", "unavailable", "W", "power"))
    h.client.sent.clear()
    h.update(sensor("sensor.p_in", "1.5", "kW", "power"))
    assert not [t for t, *_ in h.client.sent if t.endswith("/currentPower/sensor.p_in/state")], "no half value"

    manual = home({"power": "sensor.a", "power_export": "sensor.b"}, use_dashboard=False)
    manual.set_mapping(None, {"sensor.a": sensor("sensor.a", "300", "W", "power"),
                              "sensor.b": sensor("sensor.b", "100", "W", "power")})
    assert ("a/b/c/energyboxx/currentPower/sensor.a/state", "200.0") in {(t, p) for t, p, *_ in manual.client.sent}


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
    assert ("a/b/c/energyboxx/currentPower/sensor.grid_power/state", "-850.0") in sent, "signed net power, negative while exporting"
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
    assert len(h.client.sent) == 2 and h.client.sent[0][1] != state["last_updated"], "resend with a fresh timestamp"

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
    assert h.mapping().get("currentPower") == ["sensor.p1_import_w"], "a power field takes over grid power from the dashboard"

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


def test_community_subscription():
    gateway.CA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ca.crt")
    h = gateway.Home(gateway.parse_code(code(v=1, user="u", **{"pass": "p"}, base="energyboxx/sken/abc")), {}, "Home", True)
    client = gateway.make_client(h, "t", community=gateway.Community("t", True))
    subscribed = []
    client.subscribe = lambda topic, qos=0: subscribed.append((topic, qos))
    client.publish = lambda *a, **k: type("I", (), {"rc": 0})()
    client.on_connect(client, None, {}, 0)
    assert subscribed == [("energyboxx/sken/community/#", 1)], subscribed


def result(message_id, data, success=True):
    return {"id": message_id, "type": "result", "success": success, "result": data}


def test_handle_message():
    g = gateway.Gateway([home({"electricity_used": ["sensor.x"]})], "token")
    gateway.handle_message(result(2, [sensor("sensor.x", "1")]), g, {2: "states"})
    assert "sensor.x" in g.homes[0].latest and g.loaded
    gateway.handle_message({"type": "event", "event": {"data": {"entity_id": "sensor.x", "new_state": None}}}, g, {})
    assert "sensor.x" not in g.homes[0].latest and "sensor.x" not in g.states

    g.update(sensor("sensor.gone", "1"))
    gateway.handle_message(result(5, []), g, {5: "states"})
    assert "sensor.gone" not in g.states, "missing from a snapshot"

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


def test_community():
    posted = []
    gateway.set_state, original = (lambda _token, entity_id, body: posted.append((entity_id, body))), gateway.set_state
    try:
        c = gateway.Community("token", flip=True)
        c.on_message("energyboxx/sken/community/community_power_result_kw", b"-2.5")
        c.on_message("energyboxx/sken/community/community_import_price_eur", b"0.31")
        c.on_message("energyboxx/sken/community/community_Status!", b"ok")
        c.on_message("energyboxx/sken/community/power", b"1")
        for _ in range(50):
            if len(posted) == 3:
                break
            time.sleep(0.02)
        assert posted[0] == ("sensor.community_power_result_kw", {"state": "2.5", "attributes": {
            "friendly_name": "community power result kw", "source_topic": "energyboxx/sken/community/community_power_result_kw",
            "state_class": "measurement", "unit_of_measurement": "kW", "device_class": "power"}}), posted[0]
        assert posted[1][1]["attributes"]["unit_of_measurement"] == "€/kWh" and "device_class" not in posted[1][1]["attributes"]
        assert posted[2][0] == "sensor.community_status" and "state_class" not in posted[2][1]["attributes"]
        assert "sensor.power" not in c.values, "a field outside community_* never becomes an entity"
        c.on_message("energyboxx/sken/community/community_a/price_eur", b"1")
        assert "sensor.community_a_price_eur" in c.values, "nested topics keep their full path"
        time.sleep(0.1)
        posted.clear()
        c.restore()
        for _ in range(50):
            if len(posted) == len(c.values):
                break
            time.sleep(0.02)
        assert len(posted) == len(c.values) == 4, "a Home Assistant restart gets every value back"
        unflipped = gateway.Community("token", flip=False)
        unflipped.on_message("energyboxx/sken/community/community_power_result_kw", b"-2.5")
        assert unflipped.values["sensor.community_power_result_kw"]["state"] == "-2.5"
    finally:
        gateway.set_state = original


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
