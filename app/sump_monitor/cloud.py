"""healthchecks.io client for the cloud check-in ("dead man's switch").

Each paired XIAO pings its own check every minute. If the pings stop (sump controller power lost,
whole-house outage, or home internet down) healthchecks.io emails/notifies the account owner,
independently of this computer. This module only manages the checks; the device does the pinging.
"""
from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request

import certifi

API_BASE = "https://healthchecks.io/api/v3"
# Sign-up is a pop-up form on the home page (/accounts/signup/ only accepts form POSTs: HTTP 405).
SIGNUP_URL = "https://healthchecks.io/"
PING_INTERVAL_S = 60            # must match CLOUD_PING_INTERVAL_MS in firmware/src/config.h
MIN_ALERT_AFTER_S = 120     # healthchecks.io minimums: period 60 s + grace 60 s

CHECK_DESC = (
    "USB Power Monitor check-in. The monitor device checks in every minute while the USB port it is "
    "plugged into has power. DOWN means it stopped: that equipment lost power, the house lost power, or "
    "the home internet/WiFi is down. Check on the equipment.")


class CloudError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def send_fail_ping(ping_url: str, body: str, timeout: float = 20) -> None:
    """Signal a failure for a check (healthchecks.io then sends its DOWN alert). Used for test alerts."""
    req = urllib.request.Request(ping_url.rstrip("/") + "/fail", data=body.encode(), method="POST",
                                 headers={"User-Agent": "USBPowerMonitor", "Content-Type": "text/plain"})
    ctx = ssl.create_default_context(cafile=certifi.where())
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            reply = r.read().decode(errors="replace").strip()
    except urllib.error.HTTPError as e:
        raise CloudError(f"healthchecks.io refused the test (HTTP {e.code})", e.code) from None
    except (urllib.error.URLError, OSError) as e:
        raise CloudError(f"cannot reach healthchecks.io ({getattr(e, 'reason', e)})") from None
    if reply.lower() != "ok":
        raise CloudError(f"healthchecks.io replied “{reply}”")


CHECK_TAGS = "usb-power-monitor"


def check_name(device_name: str) -> str:
    return f"USB Power Monitor: {device_name}"[:100]


def grace_for(alert_after_s: int) -> int:
    """The device's alert delay is period + grace: alert this long after the last check-in."""
    return max(60, int(alert_after_s) - PING_INTERVAL_S)


class Healthchecks:
    def __init__(self, api_key: str, base: str = API_BASE, timeout: float = 20):
        self.api_key = api_key.strip()
        self.base = base.rstrip("/")
        self.timeout = timeout
        self._ctx = ssl.create_default_context(cafile=certifi.where())

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"X-Api-Key": self.api_key, "Content-Type": "application/json",
                                              "User-Agent": "USBPowerMonitor"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ctx) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise CloudError("healthchecks.io rejected the API key", 401) from None
            if e.code == 403:
                detail = e.read().decode(errors="replace")
                if "limit" in detail.lower():
                    raise CloudError("the healthchecks.io account has reached its check limit (20 on the "
                                     "free plan)", 403) from None
                raise CloudError("this API key is read-only; create a regular (read-write) API key", 403) \
                    from None
            if e.code == 404:
                raise CloudError("check not found", 404) from None
            raise CloudError(f"healthchecks.io error HTTP {e.code}", e.code) from None
        except (urllib.error.URLError, OSError) as e:
            raise CloudError(f"cannot reach healthchecks.io ({getattr(e, 'reason', e)})") from None
        return json.loads(raw) if raw else {}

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
        return {"error": f"unexpected response from healthchecks.io ({e})"}
