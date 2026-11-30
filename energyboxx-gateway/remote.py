"""Remote access: an outgoing frp tunnel (wss) that lets Energyboxx support open this Home Assistant's UI."""

import base64
import json
import logging
import os
import re
import ssl
import subprocess
import threading
import urllib.error
import urllib.request

import gateway as gw

DEFAULT_SERVER = "ha.grexxconnect.com"
DEFAULT_PORT = 443
# Shared and not secret: the tunnel server checks the per-home signature.
TUNNEL_TOKEN = "energyboxx-ha-tunnel"
NGINX_PORT = 8098
# Short, so a Home Assistant restart with a changed auth config is caught quickly.
AUTH_CHECK_INTERVAL = 15
AUTH_OK_FLAG = os.environ.get("AUTH_OK_FLAG", "/tmp/auth-ok")
NGINX_TEMPLATE = os.environ.get("NGINX_TEMPLATE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "nginx.conf"))
NGINX_CONF = os.environ.get("NGINX_CONF", "/etc/nginx/http.d/default.conf")
FRPC_CONF = os.environ.get("FRPC_CONF", "/tmp/frpc.toml")
SUPERVISOR_URL = os.environ.get("SUPERVISOR_URL", "http://supervisor")
NOTIFICATION = gw.NOTIFICATION_ID + "_remote"

log = logging.getLogger("energyboxx_gateway")


def parse_access_code(code):
    code = re.sub(r"\s", "", code or "")
    if not code:
        raise gw.CodeError("no access code is set")
    try:
        data = json.loads(base64.urlsafe_b64decode(code.replace("+", "-").replace("/", "_") + "=" * (-len(code) % 4)))
    except ValueError:
        raise gw.CodeError("the access code is not valid") from None
    if not isinstance(data, dict) or "v" not in data:
        raise gw.CodeError("the access code is incomplete")
    if data["v"] != 1:
        raise gw.CodeError("this access code version is not supported; update the add-on")
    home, secret = data.get("home"), data.get("secret")
    # These end up in TOML and in a hostname, so allow only safe characters.
    if not (isinstance(home, str) and re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", home)
            and isinstance(secret, str) and re.fullmatch(r"[A-Za-z0-9_-]{16,}", secret)):
        raise gw.CodeError("the access code is incomplete")
    server, port = data.get("server") or DEFAULT_SERVER, data.get("port") or DEFAULT_PORT
    if not (isinstance(server, str) and re.fullmatch(r"[A-Za-z0-9.-]+", server)
            and isinstance(port, int) and 1 <= port <= 65535):
        raise gw.CodeError("the access code has an invalid server")
    return {"home": home, "secret": secret, "server": server, "port": port, "url": "https://{0}.{1}".format(home, server)}


def ha_upstream(token):
    if os.environ.get("HA_UPSTREAM"):
        return os.environ["HA_UPSTREAM"]
    request = urllib.request.Request(SUPERVISOR_URL + "/core/info", headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(request, timeout=10) as response:
        info = json.loads(response.read()).get("data") or {}
    return "{0}://homeassistant:{1}".format("https" if info.get("ssl") else "http", info.get("port") or 8123)


def auth_problem(upstream):
    """Tunnel traffic reaches Home Assistant from this add-on's IP, which trusted_networks would let in without a password."""
    # Only the local homeassistant:8123 on the add-on network, often HTTPS with a self-signed certificate.
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(upstream + "/auth/providers", timeout=10, context=context) as response:
            providers = json.loads(response.read())
    except urllib.error.HTTPError as err:
        try:
            providers = json.loads(err.read())
        except ValueError:
            return "unreachable"
    except Exception:  # noqa: BLE001 - any failure means the check could not run
        return "unreachable"
    if isinstance(providers, dict) and providers.get("code") == "onboarding_required":
        return "onboarding"
    try:
        types = [p["type"] for p in providers["providers"]]
    except (KeyError, TypeError):
        return "unreachable"
    return "trusted_networks" if "trusted_networks" in types else None


REFUSALS = {
    "trusted_networks": "Home Assistant lets this add-on's network log in without a password (the trusted_networks "
                        "auth provider). Remove that network from trusted_networks and restart Home Assistant.",
    "onboarding": "Home Assistant is not set up yet. Finish onboarding first, so nobody else can create the owner "
                  "account through remote access.",
}


def frpc_config(access, log_level):
    return "\n".join([
        "loginFailExit = false",
        'serverAddr = "{0}"'.format(access["server"]),
        "serverPort = {0}".format(access["port"]),
        'transport.protocol = "wss"',
        'auth.token = "{0}"'.format(TUNNEL_TOKEN),
        'user = "{0}"'.format(access["home"]),
        'metadatas.secret = "{0}"'.format(access["secret"]),
        "transport.heartbeatInterval = 30",
        'transport.tls.trustedCaFile = "/etc/ssl/certs/ca-certificates.crt"',
        'log.to = "console"',
        'log.level = "{0}"'.format({"warning": "warn"}.get(log_level, log_level)),
        "",
        "[[proxies]]",
        'name = "ui"',
        'type = "http"',
        'localIP = "127.0.0.1"',
        "localPort = {0}".format(NGINX_PORT),
        'subdomain = "{0}"'.format(access["home"]),
        "",
    ])


def nginx_config(upstream):
    resolver = "127.0.0.11"
    try:
        with open("/etc/resolv.conf") as handle:
            for line in handle:
                if line.startswith("nameserver"):
                    resolver = line.split()[1]
                    break
    except OSError:
        pass
    if ":" in resolver:
        resolver = "[{0}]".format(resolver)
    with open(NGINX_TEMPLATE) as handle:
        template = handle.read()
    return (template.replace("__RESOLVER__", resolver).replace("__UPSTREAM__", upstream)
            .replace("__PORT__", str(NGINX_PORT)).replace("__AUTH_OK_FLAG__", AUTH_OK_FLAG))


class RemoteAccess:
    """State machine shown on the setup page: off, waiting, on, rejected, unreachable, refused, error."""

    def __init__(self, access, token, log_level="info"):
        self.access = access
        self.token = token
        self.log_level = log_level
        self.status = "waiting"
        self.detail = ""
        self.upstream = None
        self.processes = []
        self.notified = None
        self.stopped = threading.Event()

    def info(self):
        return {"status": self.status, "detail": self.detail, "url": self.access["url"]}

    def set_auth_ok(self, ok):
        if ok:
            open(AUTH_OK_FLAG, "a").close()
        elif os.path.exists(AUTH_OK_FLAG):
            os.remove(AUTH_OK_FLAG)

    def check_auth(self):
        """True when the tunnel may serve; refusing stops remote access until the add-on restarts."""
        problem = auth_problem(self.upstream)
        if problem in REFUSALS:
            self.refuse(problem)
            return False
        self.set_auth_ok(problem is None)
        return problem is None

    def refuse(self, problem):
        self.set_auth_ok(False)
        self.status, self.detail = "refused", problem
        log.error("Remote access stopped: %s", REFUSALS[problem])
        gw.notify(self.token, "Energyboxx remote access stopped: " + REFUSALS[problem], NOTIFICATION)
        self.stop()

    def stop(self):
        self.stopped.set()
        for process in self.processes:
            if process.poll() is None:
                process.terminate()

    def watch_frpc(self, process):
        for raw in process.stdout:
            line = raw.decode("utf-8", "replace").rstrip()
            print(line, flush=True)
            if "start proxy success" in line:
                self.notified = None
                self.status, self.detail = "on", ""
                log.info("Remote access is on: Energyboxx support can open this Home Assistant at %s "
                         "(a Home Assistant login is still required).", self.access["url"])
                gw.dismiss(self.token, NOTIFICATION)
            elif "unknown home or wrong secret" in line or "may only register its own subdomain" in line:
                self.status, self.detail = "rejected", ""
                if self.notified != "rejected":
                    self.notified = "rejected"
                    gw.notify(self.token, "The Energyboxx tunnel rejected the remote access code. Copy the code again "
                              "from the Energyboxx platform on the add-on's setup page.", NOTIFICATION)
            elif "connect to server error" in line or "start error" in line:
                self.status, self.detail = "unreachable", line.rsplit("error: ", 1)[-1]
                if not self.notified:
                    self.notified = "unreachable"
                    gw.notify(self.token, "Remote access is not available: the add-on cannot connect to the Energyboxx "
                              "tunnel ({0}). It keeps retrying.".format(self.detail), NOTIFICATION)

    def run(self):
        try:
            self.upstream = ha_upstream(self.token)
            with open(NGINX_CONF, "w") as handle:
                handle.write(nginx_config(self.upstream))
            old = os.umask(0o077)
            try:
                with open(FRPC_CONF, "w") as handle:
                    handle.write(frpc_config(self.access, self.log_level))
            finally:
                os.umask(old)
        except Exception as err:  # noqa: BLE001 - remote access must never stop the rest of the add-on
            self.status, self.detail = "error", str(err)
            log.error("Remote access cannot start: %s", err)
            return
        self.set_auth_ok(False)
        while not self.stopped.is_set() and not self.check_auth():
            if self.stopped.is_set():
                return
            log.warning("Remote access waits for Home Assistant at %s.", self.upstream)
            self.stopped.wait(AUTH_CHECK_INTERVAL)
        if self.stopped.is_set():
            return
        log.info("Remote access: connecting to %s:%s as %s.", self.access["server"], self.access["port"], self.access["home"])
        self.processes = [
            subprocess.Popen(["nginx", "-g", "daemon off;"]),
            subprocess.Popen(["frpc", "-c", FRPC_CONF], stdout=subprocess.PIPE, stderr=subprocess.STDOUT),
        ]
        threading.Thread(target=self.watch_frpc, args=(self.processes[1],), daemon=True).start()
        # Fail closed: while the check cannot run, nginx answers 503.
        while not self.stopped.wait(AUTH_CHECK_INTERVAL):
            if any(p.poll() is not None for p in self.processes):
                self.status, self.detail = "error", "nginx or frpc stopped"
                log.error("Remote access stopped: nginx or frpc exited.")
                self.stop()
                return
            self.check_auth()

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()
        return self


def start(options, token):
    """Remote access from the options; None when it is switched off or has no code."""
    code = (options.get("remote_access_code") or "").strip()
    if not code or options.get("remote_access") is False:
        return None
    try:
        access = parse_access_code(code)
    except gw.CodeError as err:
        log.error("Remote access code problem: %s", err)
        gw.notify(token, "Energyboxx remote access cannot start: {0}. Paste the remote access code from the Energyboxx "
                  "platform on the add-on's setup page.".format(err), NOTIFICATION)
        return None
    return RemoteAccess(access, token, options.get("log_level") or "info").start()

