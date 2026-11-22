"""Client for the cloud check-in ("dead man's switch"): healthchecks.io or a self-hosted server.

Each paired XIAO pings its own check every minute. If the pings stop (equipment power lost,
whole-house outage, or home internet down) the service emails/notifies the account owner,
independently of this computer. This module only manages the checks; the device does the pinging.

The service is healthchecks.io unless the user enters a custom server: any self-hosted copy of the
open-source Healthchecks software (same v3 API). See docs/self-hosting.md.
"""
from __future__ import annotations

import hashlib
import json
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request

import certifi

HOSTED_ROOT = "https://healthchecks.io"
HOSTED_LABEL = "healthchecks.io"
# Sign-up is a pop-up form on the home page (/accounts/signup/ only accepts form POSTs: HTTP 405).
SIGNUP_URL = "https://healthchecks.io/"
PING_INTERVAL_S = 60            # must match CLOUD_PING_INTERVAL_MS in firmware/src/config.h
MIN_ALERT_AFTER_S = 120     # Healthchecks minimums: period 60 s + grace 60 s
MAX_PING_URL_LEN = 200          # must match MAX_PING_URL_LEN in firmware/src/config.h
USER_AGENT = "Wattchdog"

# SHA-256 of the root certificates the device firmware trusts (firmware/src/root_cas.h). A custom
# server's HTTPS certificate must chain to one of these or the device can't check in.
DEVICE_TRUSTED_ROOTS = {
    "c90f26f0fb1b4018b22227519b5ca2b53e2ca5b3be5cf18efe1bef47380c5383": "Sectigo Public Server Authentication Root E46",
    "7bb647a62aeeac88bf257aa522d01ffea395e0ab45c73f93f65654ec38f25a06": "Sectigo Public Server Authentication Root R46",
    "4ff460d54b9c86dabfbcfc5712e0400d2bed3fbc4d4fbdaa86e06adcd2a9ad7a": "USERTrust ECC Certification Authority",
    "e793c9b02fd8aa13e21c31228accb08119643b749c898964b1746d46c3d4cbd2": "USERTrust RSA Certification Authority",
    "96bcec06264976f37460779acf28c5a7cfe8a3c0aae11a8ffcee05c0bddf08c6": "ISRG Root X1",
    "69729b8e15a86efc177a57afb7171dfc64add28c2fca8cf1507e34453ccb1470": "ISRG Root X2",
}

CHECK_DESC = (
    "Wattchdog check-in. The monitor device checks in every minute while the USB port it is "
    "plugged into has power. DOWN means it stopped: that equipment lost power, the house lost power, or "
    "the home internet/WiFi is down. Check on the equipment.")


class CloudError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def normalize_server(url: str) -> str:
    """Clean up a custom server address. "" (or healthchecks.io itself) means healthchecks.io.

    Accepts what people paste: trailing slashes, the API address, or a bare host name.
    Raises ValueError with a readable message for anything unusable.
    """
    url = (url or "").strip()
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        raise ValueError("the server address must start with https:// (the device only checks in over HTTPS)")
    if not parts.hostname:
        raise ValueError("that doesn't look like a server address")
    if parts.query or parts.fragment or parts.username or parts.password:
        raise ValueError("enter just the server's address, for example https://alerts.example.com")
    path = parts.path.rstrip("/")
    for suffix in ("/api/v3", "/api/v2", "/api/v1", "/api"):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    root = urllib.parse.urlunsplit(("https", parts.netloc.lower(), path, "", ""))
    return "" if root in (HOSTED_ROOT, "https://www.healthchecks.io") else root


def site_root(server: str) -> str:
    return server or HOSTED_ROOT


def service_label(server: str) -> str:
    """Name to show people: "healthchecks.io", or the custom server's host name."""
    return urllib.parse.urlsplit(server).netloc if server else HOSTED_LABEL


def device_trust_problem(server: str, timeout: float = 15) -> str | None:
    """Return a message if the device firmware wouldn't trust the server's HTTPS certificate.

    Returns None when it would, or when this can't be determined here (older Python, or the
    connection itself fails, which connecting with the API key will report anyway).
    """
    parts = urllib.parse.urlsplit(server)
    host, port = parts.hostname, parts.port or 443
    ctx = ssl.create_default_context(cafile=certifi.where())
    try:
        with socket.create_connection((host, port), timeout=timeout) as raw, \
                ctx.wrap_socket(raw, server_hostname=host) as tls:
            if not hasattr(tls, "get_verified_chain"):          # Python < 3.13
                return None
            chain = tls.get_verified_chain()
    except (OSError, ssl.SSLError):
        return None
    if any(hashlib.sha256(bytes(c)).hexdigest() in DEVICE_TRUSTED_ROOTS for c in chain):
        return None
    return (f"{service_label(server)} uses an HTTPS certificate the monitor device doesn't recognize, so the "
            "device couldn't check in. The server needs a Let's Encrypt certificate (see the self-hosting "
            "guide).")


def send_fail_ping(ping_url: str, body: str, label: str = HOSTED_LABEL, timeout: float = 20) -> None:
    """Signal a failure for a check (the service then sends its DOWN alert). Used for test alerts."""
    req = urllib.request.Request(ping_url.rstrip("/") + "/fail", data=body.encode(), method="POST",
                                 headers={"User-Agent": USER_AGENT, "Content-Type": "text/plain"})
    ctx = ssl.create_default_context(cafile=certifi.where())
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            reply = r.read().decode(errors="replace").strip()
    except urllib.error.HTTPError as e:
        raise CloudError(f"{label} refused the test (HTTP {e.code})", e.code) from None
    except (urllib.error.URLError, OSError) as e:
        raise CloudError(f"cannot reach {label} ({getattr(e, 'reason', e)})") from None
    if reply.lower() != "ok":
        raise CloudError(f"{label} replied “{reply}”")


CHECK_TAGS = "wattchdog"


def check_name(device_name: str) -> str:
    return f"Wattchdog: {device_name}"[:100]


def grace_for(alert_after_s: int) -> int:
    """The device's alert delay is period + grace: alert this long after the last check-in."""
    return max(60, int(alert_after_s) - PING_INTERVAL_S)


class Healthchecks:
    """Management API (v3) of healthchecks.io (server="") or a self-hosted Healthchecks server."""

    def __init__(self, api_key: str, server: str = "", timeout: float = 20):
        self.api_key = api_key.strip()
        self.server = server
        self.label = service_label(server)
        self.base = site_root(server) + "/api/v3"
        self.timeout = timeout
        self._ctx = ssl.create_default_context(cafile=certifi.where())

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"X-Api-Key": self.api_key, "Content-Type": "application/json",
                                              "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ctx) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise CloudError(f"{self.label} rejected the API key", 401) from None
            if e.code == 403:
                detail = e.read().decode(errors="replace")
                if "limit" in detail.lower():
                    plan = " (20 on the free plan)" if not self.server else ""
                    raise CloudError(f"the {self.label} account has reached its check limit{plan}", 403) \
                        from None
                raise CloudError("this API key is read-only; create a regular (read-write) API key", 403) \
                    from None
            if e.code == 404:
                raise CloudError("check not found", 404) from None
            raise CloudError(f"{self.label} error HTTP {e.code}", e.code) from None
        except (urllib.error.URLError, OSError) as e:
            raise CloudError(f"cannot reach {self.label} ({getattr(e, 'reason', e)})") from None
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            raise CloudError(f"{self.label} didn't answer like a Healthchecks server (check the address)") \
                from None

    # ---------------------------------------------------------------- API

    def list_channels(self) -> list[dict]:
        """Integrations (email, ntfy, ...) in the project. Also validates the key."""
        return self._call("GET", "/channels/").get("channels", [])

    def create_check(self, name: str, threshold_s: int) -> dict:
        return self._call("POST", "/checks/", {
            "name": name, "desc": CHECK_DESC, "tags": CHECK_TAGS,
            "timeout": PING_INTERVAL_S, "grace": grace_for(threshold_s),
            "channels": "*", "manual_resume": True,
        })

    def update_check(self, uuid: str, **fields) -> dict:
        return self._call("POST", f"/checks/{uuid}", fields)

    def get_check(self, uuid: str) -> dict:
        return self._call("GET", f"/checks/{uuid}")

    def pause(self, uuid: str) -> dict:
        return self._call("POST", f"/checks/{uuid}/pause", {})

    def resume(self, uuid: str) -> dict:
        return self._call("POST", f"/checks/{uuid}/resume", {})

    def delete_check(self, uuid: str) -> None:
        try:
            self._call("DELETE", f"/checks/{uuid}")
        except CloudError as e:
            if e.status != 404:
                raise


def sync_device(hc: Healthchecks, name: str, threshold_s: int, uuid: str, armed: bool) -> dict:
    """Make one device's check exist and match settings; pause it while disarmed.

    Returns {"uuid", "ping_url", "status", "last_ping", "created"} or {"error"}. Blocking (network).
    """
    try:
        chk = None
        if uuid:
            try:
                chk = hc.get_check(uuid)
            except CloudError as e:
                if e.status != 404:          # deleted on the website → recreate below
                    raise
        created = chk is None
        if created:
            chk = hc.create_check(check_name(name), threshold_s)
        uuid, ping_url = chk["uuid"], chk["ping_url"]
        if not ping_url.startswith("https://") or len(ping_url) > MAX_PING_URL_LEN:
            return {"error": f"{hc.label}'s check-in address must start with https:// and be at most "
                             f"{MAX_PING_URL_LEN} characters (server setting PING_ENDPOINT)"}
        # Everything the app sets is kept in sync, so wording changes in new versions reach old checks.
        want = {"name": check_name(name), "grace": grace_for(threshold_s), "timeout": PING_INTERVAL_S,
                "desc": CHECK_DESC, "tags": CHECK_TAGS}
        if any(chk.get(k) != v for k, v in want.items()):
            chk = hc.update_check(uuid, **want)
        paused = chk.get("status") == "paused"
        if armed and paused:
            chk = hc.resume(uuid)
        elif not armed and not paused:
            chk = hc.pause(uuid)
        return {"uuid": uuid, "ping_url": ping_url, "status": chk.get("status", ""),
                "last_ping": chk.get("last_ping"), "created": created}
    except CloudError as e:
        return {"error": str(e)}
    except (KeyError, ValueError, TypeError) as e:
        return {"error": f"unexpected response from {hc.label} ({e})"}
