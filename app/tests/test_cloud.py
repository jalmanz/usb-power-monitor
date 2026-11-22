"""Healthchecks (healthchecks.io or self-hosted) client + sync logic against a local fake of the v3 API."""
import json
import threading
import uuid as uuidlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sump_monitor import cloud

KEY = "k" * 32


class FakeHC:
    def __init__(self):
        self.checks: dict[str, dict] = {}
        self.calls: list[str] = []
        self.limit = 20
        self.ping_endpoint = "https://hc-ping.com/"


def start_fake() -> tuple[FakeHC, object]:
    """Start a fake healthchecks.io v3 API on localhost. Returns (state, server) — call server.shutdown()."""
    state = FakeHC()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj=None):
            body = json.dumps(obj or {}).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _route(self, method):
            state.calls.append(f"{method} {self.path}")
            if self.path.startswith("/ping/") and self.path.endswith("/fail"):
                u = self.path.split("/")[2]
                if u in state.checks:
                    state.checks[u]["status"] = "down"
                body = b"OK" if u in state.checks else b"not found"
                self.send_response(200 if u in state.checks else 404)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.headers.get("X-Api-Key") != KEY:
                return self._send(401, {"error": "wrong api key"})
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n)) if n else {}
            parts = [p for p in self.path.split("/") if p][2:]      # strip api/v3
            if parts == ["channels"] and method == "GET":
                return self._send(200, {"channels": [{"id": "x", "name": "me@example.com", "kind": "email"}]})
            if parts == ["checks"] and method == "POST":
                if len(state.checks) >= state.limit:
                    return self._send(403, {"error": "The account has hit its check limit."})
                u = str(uuidlib.uuid4())
                state.checks[u] = {"uuid": u, "ping_url": f"{state.ping_endpoint}{u}", "status": "new",
                                   "last_ping": None,
                                   **{k: body[k] for k in ("name", "timeout", "grace", "desc", "tags")}}
                return self._send(201, state.checks[u])
            if len(parts) >= 2 and parts[0] == "checks":
                c = state.checks.get(parts[1])
                if c is None:
                    return self._send(404, {"error": "not found"})
                if len(parts) == 3 and method == "POST":
                    c["status"] = "paused" if parts[2] == "pause" else "new"
                    return self._send(200, c)
                if method == "GET":
                    return self._send(200, c)
                if method == "POST":
                    c.update({k: v for k, v in body.items() if k in ("name", "grace", "timeout", "desc", "tags")})
                    return self._send(200, c)
                if method == "DELETE":
                    return self._send(200, state.checks.pop(parts[1]))
            self._send(404, {"error": "no route"})

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

        def do_DELETE(self):
            self._route("DELETE")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    state.root = f"http://127.0.0.1:{srv.server_port}"
    state.base = state.root + "/api/v3"
    return state, srv


@pytest.fixture
def server():
    state, srv = start_fake()
    yield state
    srv.shutdown()


def hc(server, key=KEY):
    return cloud.Healthchecks(key, server=server.root)


def test_bad_key(server):
    with pytest.raises(cloud.CloudError, match="rejected the API key"):
        hc(server, "wrong").list_channels()


def test_channels(server):
    assert hc(server).list_channels()[0]["kind"] == "email"


def test_sync_creates_then_reuses(server):
    r = cloud.sync_device(hc(server), "Basement", 90, "", armed=True)
    assert r["created"] and r["ping_url"].startswith("https://hc-ping.com/")
    c = server.checks[r["uuid"]]
    assert c["timeout"] == 60 and c["grace"] == 60 and c["name"] == "Wattchdog: Basement"
    r2 = cloud.sync_device(hc(server), "Basement", 90, r["uuid"], armed=True)
    assert not r2["created"] and r2["uuid"] == r["uuid"] and len(server.checks) == 1


def test_sync_updates_name_and_grace(server):
    r = cloud.sync_device(hc(server), "Basement", 90, "", armed=True)
    cloud.sync_device(hc(server), "Garage", 300, r["uuid"], armed=True)
    c = server.checks[r["uuid"]]
    assert c["name"] == "Wattchdog: Garage" and c["grace"] == 240


def test_sync_pause_and_resume(server):
    r = cloud.sync_device(hc(server), "B", 90, "", armed=False)
    assert r["status"] == "paused"
    r = cloud.sync_device(hc(server), "B", 90, r["uuid"], armed=True)
    assert r["status"] == "new"


def test_sync_recreates_deleted_check(server):
    r = cloud.sync_device(hc(server), "B", 90, "", armed=True)
    server.checks.clear()                                   # user deleted it on the website
    r2 = cloud.sync_device(hc(server), "B", 90, r["uuid"], armed=True)
    assert r2["created"] and r2["uuid"] != r["uuid"]


def test_sync_reports_errors(server):
    server.limit = 0
    assert "check limit" in cloud.sync_device(hc(server), "B", 90, "", armed=True)["error"]
    assert "rejected" in cloud.sync_device(hc(server, "bad"), "B", 90, "", armed=True)["error"]


def test_unreachable():
    r = cloud.sync_device(cloud.Healthchecks(KEY, server="http://127.0.0.1:9", timeout=2), "B", 90, "", True)
    assert "cannot reach" in r["error"]


def test_delete_ignores_missing(server):
    hc(server).delete_check(str(uuidlib.uuid4()))


def test_fail_ping_marks_down(server):
    r = cloud.sync_device(hc(server), "B", 180, "", armed=True)
    ping_base = server.base.replace("/api/v3", "/ping")
    cloud.send_fail_ping(f"{ping_base}/{r['uuid']}", "test")
    assert server.checks[r["uuid"]]["status"] == "down"
    with pytest.raises(cloud.CloudError, match="refused"):
        cloud.send_fail_ping(f"{ping_base}/{uuidlib.uuid4()}", "test")


def test_sync_refreshes_old_description_and_tags(server):
    r = cloud.sync_device(hc(server), "B", 180, "", armed=True)
    server.checks[r["uuid"]].update(desc="Sump Pump Monitor cloud check-in…", tags="sump-pump-monitor")
    cloud.sync_device(hc(server), "B", 180, r["uuid"], armed=True)
    c = server.checks[r["uuid"]]
    assert c["desc"] == cloud.CHECK_DESC and c["tags"] == "wattchdog" and "Sump" not in c["desc"]


# ---------------------------------------------------------------- custom (self-hosted) server

@pytest.mark.parametrize("typed, want", [
    ("", ""),
    ("   ", ""),
    ("https://healthchecks.io", ""),
    ("https://healthchecks.io/", ""),
    ("healthchecks.io", ""),
    ("alerts.example.com", "https://alerts.example.com"),
    ("https://Alerts.Example.com/", "https://alerts.example.com"),
    ("https://alerts.example.com/api/v3/", "https://alerts.example.com"),
    ("https://example.com/hc/", "https://example.com/hc"),
    ("https://example.com:8443", "https://example.com:8443"),
])
def test_normalize_server(typed, want):
    assert cloud.normalize_server(typed) == want


@pytest.mark.parametrize("typed", ["http://alerts.example.com", "https://alerts.example.com/?x=1",
                                   "https://user:pw@alerts.example.com", "https://"])
def test_normalize_server_rejects(typed):
    with pytest.raises(ValueError):
        cloud.normalize_server(typed)


def test_labels():
    assert cloud.service_label("") == "healthchecks.io"
    assert cloud.service_label("https://alerts.example.com") == "alerts.example.com"
    assert cloud.site_root("") == "https://healthchecks.io"
    assert cloud.Healthchecks(KEY, server="https://alerts.example.com").base == "https://alerts.example.com/api/v3"


def test_custom_server_messages_name_it(server):
    with pytest.raises(cloud.CloudError, match="127.0.0.1.* rejected the API key"):
        hc(server, "wrong").list_channels()
    server.limit = 0
    err = cloud.sync_device(hc(server), "B", 90, "", armed=True)["error"]
    assert "check limit" in err and "free plan" not in err


def test_custom_server_ping_url_must_be_https(server):
    server.ping_endpoint = "http://alerts.example.com/ping/"
    assert "https://" in cloud.sync_device(hc(server), "B", 90, "", armed=True)["error"]
    server.ping_endpoint = "https://alerts.example.com/" + "p" * 200 + "/"
    assert "200 characters" in cloud.sync_device(hc(server), "B", 90, "", armed=True)["error"]
    server.ping_endpoint = "https://alerts.example.com/ping/"
    r = cloud.sync_device(hc(server), "B", 90, "", armed=True)
    assert r["ping_url"].startswith("https://alerts.example.com/ping/")


def test_not_a_healthchecks_server():
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = b"<html>hello</html>"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(cloud.CloudError, match="Healthchecks server"):
            cloud.Healthchecks(KEY, server=f"http://127.0.0.1:{srv.server_port}").list_channels()
    finally:
        srv.shutdown()


def test_device_trusted_roots_match_firmware():
    """The app's list of certificates the device trusts must match firmware/src/root_cas.h."""
    import hashlib
    import pathlib
    import re
    import ssl
    src = (pathlib.Path(__file__).parents[2] / "firmware" / "src" / "root_cas.h").read_text()
    pems = re.findall(r'"(-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----)',
                      src.replace('\\n"\n    "', "\n").replace("\\n", "\n"), re.S)
    got = {hashlib.sha256(ssl.PEM_cert_to_DER_cert(p)).hexdigest() for p in pems}
    assert len(pems) == 6 and got == set(cloud.DEVICE_TRUSTED_ROOTS)


# ---------------------------------------------------------------- controller: choosing the service

@pytest.fixture
def ctl(tmp_path, monkeypatch):
    from PySide6.QtCore import QCoreApplication
    from sump_monitor import config, controller
    QCoreApplication.instance() or QCoreApplication([])
    monkeypatch.setattr(config, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(config, "log_path", lambda: tmp_path / "events.log")
    secrets = {}
    monkeypatch.setattr(config, "set_cloud_key", lambda k: secrets.__setitem__("k", k))
    monkeypatch.setattr(config, "get_cloud_key", lambda: secrets.get("k"))
    monkeypatch.setattr(config, "delete_cloud_key", lambda: secrets.pop("k", None))
    c = controller.Controller()
    yield c
    c.log.close()


def test_old_config_defaults_to_healthchecks_io(ctl):
    assert ctl.cfg.cloud_server == "" and ctl.service_name() == "healthchecks.io"
    assert ctl.service_url() == "https://healthchecks.io"


def test_custom_server_is_saved_and_used(ctl, server):
    from sump_monitor import config
    from sump_monitor.config import DeviceConfig
    server.ping_endpoint = "https://alerts.example.com/ping/"
    ctl.cfg.devices["AA:BB:CC:DD:EE:FF"] = DeviceConfig(mac="AA:BB:CC:DD:EE:FF", name="Basement")
    ctl.cloud_connect(KEY, server.root)
    assert config.load().cloud_server == server.root and ctl.service_name().startswith("127.0.0.1:")
    r = ctl.cloud_prepare("AA:BB:CC:DD:EE:FF", "Basement", 180)
    assert r["ping_url"].startswith("https://alerts.example.com/ping/")
    assert server.checks[r["uuid"]]["name"] == "Wattchdog: Basement"


def test_switching_service_clears_old_checks(ctl, server):
    from sump_monitor.config import DeviceConfig
    ctl.cfg.devices["AA:BB:CC:DD:EE:FF"] = DeviceConfig(mac="AA:BB:CC:DD:EE:FF", name="B", cloud_uuid="u",
                                                         cloud_ping_url="https://hc-ping.com/u",
                                                         cloud_on_device=True)
    other, other_srv = start_fake()          # a second server (never touch the real healthchecks.io)
    try:
        ctl.cloud_connect(KEY, other.root)
        ctl.cloud_disconnect()
        d = ctl.cfg.devices["AA:BB:CC:DD:EE:FF"]
        assert not ctl.cloud_enabled() and d.cloud_uuid == "" and not d.cloud_on_device
        ctl.cloud_connect(KEY, server.root)
        assert ctl.cfg.cloud_server == server.root and ctl.cloud_enabled()
    finally:
        other_srv.shutdown()
