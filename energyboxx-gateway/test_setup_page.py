"""Plain-assert checks for setup_page.py and remote.py. Run: python3 test_setup_page.py"""

import base64
import json
import os
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TMP = tempfile.mkdtemp()
os.environ.update(OPTIONS_FILE=os.path.join(TMP, "options.json"), INGRESS_IP="127.0.0.1", SETUP_PORT="0",
                  AUTH_OK_FLAG=os.path.join(TMP, "auth-ok"))

import gateway as gw  # noqa: E402
import remote  # noqa: E402
import setup_page  # noqa: E402


def code(base="eb/prod/one", **extra):
    return base64.b64encode(json.dumps(dict({"v": 1, "user": "u", "pass": "p", "base": base}, **extra)).encode()).decode()


def access_code(**fields):
    data = dict({"v": 1, "home": "1-10174-32857", "secret": "a" * 64}, **fields)
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


def raises(fn, error, text):
    try:
        fn()
    except error as err:
        assert text in str(err), err
    else:
        raise AssertionError("expected " + error.__name__)


def test_build_options():
    current = {"connection_code": code(), "log_level": "debug", "remote_access_code": access_code()}
    options = setup_page.build_options(current, {"homes": [{"source": 0, "code": "", "choices": {
        "electricity_used": ["sensor.a", "sensor.b", "sensor.c"], "gas": ["sensor.g", "sensor.h"], "ev_in": ["x.not_a_sensor"]}}],
        "flip_power_result_kw": False, "remote_access": True})
    assert options["connection_code"] == current["connection_code"], "an empty code field keeps the stored code"
    assert options["electricity_used"] == "sensor.a, sensor.b" and options["gas"] == "sensor.g", "limits per field"
    assert "ev_in" not in options, "only sensors"
    assert options["log_level"] == "debug" and options["flip_power_result_kw"] is False and options["homes"] == []
    assert options["remote_access_code"] == current["remote_access_code"], "an empty remote code field keeps it"

    two = setup_page.build_options(current, {"homes": [
        {"source": 0, "code": "", "choices": {}}, {"source": None, "code": code("eb/prod/two"), "choices": {"heat_pump": ["sensor.hp"]}}]})
    assert two["connection_code"] == "" and [h["code"] for h in two["homes"]] == [current["connection_code"], code("eb/prod/two")]
    assert two["homes"][1]["heat_pump"] == "sensor.hp"

    remote_only = setup_page.build_options({}, {"homes": [], "remote_access_code": access_code()})
    assert remote_only["connection_code"] == "" and remote_only["remote_access_code"], "remote access without measurements"

    raises(lambda: setup_page.build_options({}, {"homes": []}), setup_page.SaveError, "paste a connection code")
    raises(lambda: setup_page.build_options({}, []), setup_page.SaveError, "no homes")
    raises(lambda: setup_page.build_options({}, {"homes": ["x"]}), setup_page.SaveError, "no homes")
    raises(lambda: setup_page.build_options({}, {"homes": [{"source": None, "code": ""}]}), setup_page.SaveError, "home 1 has no")
    raises(lambda: setup_page.build_options({}, {"homes": [{"code": "nope"}]}), setup_page.SaveError, "not valid")
    raises(lambda: setup_page.build_options(current, {"homes": [{"source": 0}, {"code": current["connection_code"]}]}),
           setup_page.SaveError, "used twice")
    raises(lambda: setup_page.build_options({}, {"homes": [], "remote_access_code": "bad"}), setup_page.SaveError, "remote access")
    off = setup_page.build_options({}, {"homes": [{"code": code()}], "remote_access_code": "bad", "remote_access": False})
    assert off["remote_access"] is False, "a bad remote code does not block saving while remote access is off"


def test_page_state():
    h = gw.Home(gw.parse_code(code()), {"ev_in": "sensor.ev"}, "Home", True)
    g = gw.Gateway([h], "t")
    g.states = {
        "sensor.p1": {"entity_id": "sensor.p1", "state": "5", "attributes": {"unit_of_measurement": "kWh", "friendly_name": "P1"}},
        "sensor.w": {"entity_id": "sensor.w", "state": "7", "attributes": {"unit_of_measurement": "W"}},
        "sensor.t": {"entity_id": "sensor.t", "state": "21", "attributes": {"unit_of_measurement": "°C"}},
        "light.x": {"entity_id": "light.x", "state": "on", "attributes": {"unit_of_measurement": "W"}},
        "sensor.community_power_import_kw": {"entity_id": "sensor.community_power_import_kw", "state": "1",
                                             "attributes": {"unit_of_measurement": "kW", "source_topic": "x"}},
    }
    g.prefs = {"energy_sources": [{"type": "grid", "stat_energy_from": "sensor.p1", "power_config": {"stat_rate": "sensor.w"}}]}
    state = setup_page.page_state(g, {"connection_code": code(), "ev_in": "sensor.ev", "remote_access_code": access_code()})
    assert [s["entity_id"] for s in state["sensors"]["energy"]] == ["sensor.p1"]
    assert [s["entity_id"] for s in state["sensors"]["power"]] == ["sensor.w"], "matching unit, not the community's own sensors"
    assert state["dashboard"]["electricity_used"] == ["sensor.p1"] and state["dashboard"]["power_export"] == ["sensor.w"]
    assert state["homes"] == [{"code_set": True, "dashboard": True, "choices": dict(
        {f: [] for f in setup_page.FIELDS}, ev_in=["sensor.ev"])}]
    assert "connection_code" not in json.dumps(state) or code() not in json.dumps(state), "codes never leave the add-on"
    assert access_code() not in json.dumps(state)
    assert state["remote_code_set"] and state["status"]["remote"] == {"status": "off"}


class FakeSupervisor(BaseHTTPRequestHandler):
    calls = []

    def log_message(self, *_args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        FakeSupervisor.calls.append((self.path, json.loads(body or b"{}"), self.headers.get("Authorization")))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"result": "ok"}')


def test_http():
    sup = ThreadingHTTPServer(("127.0.0.1", 0), FakeSupervisor)
    threading.Thread(target=sup.serve_forever, daemon=True).start()
    setup_page.SUPERVISOR_URL = "http://127.0.0.1:{0}".format(sup.server_port)
    setup_page.RESTART_DELAY = 0
    os.environ["SUPERVISOR_TOKEN"] = "tok"
    with open(os.environ["OPTIONS_FILE"], "w") as handle:
        json.dump({"connection_code": code()}, handle)
    g = gw.Gateway([], "t")
    server = setup_page.start(g)
    base = "http://127.0.0.1:{0}".format(server.server_port)
    try:
        page = urllib.request.urlopen(base + "/").read()
        assert b"Energyboxx" in page
        state = json.loads(urllib.request.urlopen(base + "/api/state").read())
        assert state["homes"][0]["code_set"]

        def post(body):
            req = urllib.request.Request(base + "/api/save", data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
            try:
                return urllib.request.urlopen(req).status, None
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read())

        assert post({"homes": [{"code": "bad"}]})[0] == 400
        assert FakeSupervisor.calls == [], "invalid input never reaches the Supervisor"
        assert post({"homes": [{"source": 0, "choices": {"gas": ["sensor.g"]}}]})[0] == 200
        for _ in range(100):
            if len(FakeSupervisor.calls) == 2:
                break
            threading.Event().wait(0.02)
        (path, body, auth), (restart, _, _) = FakeSupervisor.calls
        assert path == "/addons/self/options" and body["options"]["gas"] == "sensor.g" and auth == "Bearer tok"
        assert body["options"]["connection_code"] == code()
        assert restart == "/addons/self/restart"

        setup_page.INGRESS_IP = "10.0.0.1"
        try:
            urllib.request.urlopen(base + "/api/state")
        except urllib.error.HTTPError as err:
            assert err.code == 403, "only Home Assistant's ingress proxy may reach the page"
        else:
            raise AssertionError("expected 403")
    finally:
        setup_page.INGRESS_IP = "127.0.0.1"
        server.shutdown()
        sup.shutdown()


def test_access_code():
    access = remote.parse_access_code(access_code())
    assert access == {"home": "1-10174-32857", "secret": "a" * 64, "server": "ha.grexxconnect.com", "port": 443,
                      "url": "https://1-10174-32857.ha.grexxconnect.com"}
    std = base64.b64encode(json.dumps({"v": 1, "home": "h1", "secret": "b" * 20}).encode()).decode()
    assert remote.parse_access_code(" " + std + "\n")["home"] == "h1", "standard base64 and whitespace"
    raises(lambda: remote.parse_access_code(""), gw.CodeError, "no access code")
    raises(lambda: remote.parse_access_code("%%%"), gw.CodeError, "not valid")
    raises(lambda: remote.parse_access_code(access_code(v=2)), gw.CodeError, "version")
    raises(lambda: remote.parse_access_code(access_code(home="Bad_Home")), gw.CodeError, "incomplete")
    raises(lambda: remote.parse_access_code(access_code(secret='a"; inject')), gw.CodeError, "incomplete")
    raises(lambda: remote.parse_access_code(access_code(server="x y")), gw.CodeError, "invalid server")
    raises(lambda: remote.parse_access_code(access_code(port=70000)), gw.CodeError, "invalid server")
    config = remote.frpc_config(access, "warning")
    assert 'transport.protocol = "wss"' in config and 'log.level = "warn"' in config and "localPort = 8098" in config
    assert remote.start({"remote_access_code": access_code(), "remote_access": False}, "t") is None, "switched off"
    assert remote.start({}, "t") is None


class FakeHA(BaseHTTPRequestHandler):
    reply = (200, {"providers": [{"type": "homeassistant"}]})

    def log_message(self, *_args):
        pass

    def do_GET(self):
        status, body = FakeHA.reply
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())


def test_auth_guard():
    ha = ThreadingHTTPServer(("127.0.0.1", 0), FakeHA)
    threading.Thread(target=ha.serve_forever, daemon=True).start()
    upstream = "http://127.0.0.1:{0}".format(ha.server_port)
    try:
        assert remote.auth_problem(upstream) is None
        FakeHA.reply = (200, {"providers": [{"type": "homeassistant"}, {"type": "trusted_networks"}]})
        assert remote.auth_problem(upstream) == "trusted_networks"
        FakeHA.reply = (400, {"message": "Onboarding not finished", "code": "onboarding_required"})
        assert remote.auth_problem(upstream) == "onboarding"
        FakeHA.reply = (200, {"weird": True})
        assert remote.auth_problem(upstream) == "unreachable"
        assert remote.auth_problem("http://127.0.0.1:1") == "unreachable"

        notes = []
        gw.notify, original = (lambda _t, message, _id=None: notes.append(message)), gw.notify
        try:
            r = remote.RemoteAccess(remote.parse_access_code(access_code()), "t")
            r.upstream = upstream
            FakeHA.reply = (200, {"providers": [{"type": "homeassistant"}]})
            assert r.check_auth() and os.path.exists(remote.AUTH_OK_FLAG), "a passing check opens the gate"
            r.upstream = "http://127.0.0.1:1"
            assert not r.check_auth() and not os.path.exists(remote.AUTH_OK_FLAG), "fail closed while the check cannot run"
            r.upstream = upstream
            FakeHA.reply = (200, {"providers": [{"type": "trusted_networks"}]})
            assert not r.check_auth() and r.status == "refused" and r.detail == "trusted_networks" and r.stopped.is_set()
            assert not os.path.exists(remote.AUTH_OK_FLAG) and "trusted_networks" in notes[-1]
        finally:
            gw.notify = original
    finally:
        FakeHA.reply = (200, {"providers": [{"type": "homeassistant"}]})
        ha.shutdown()


def test_nginx_config():
    remote.NGINX_TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nginx.conf")
    config = remote.nginx_config("http://homeassistant:8123")
    assert "listen 127.0.0.1:8098;" in config and "set $upstream http://homeassistant:8123;" in config
    assert "__" not in config, "every placeholder is filled"
    assert "if (!-f {0})".format(remote.AUTH_OK_FLAG) in config


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
