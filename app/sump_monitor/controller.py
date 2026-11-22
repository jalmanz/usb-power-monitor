"""Application core for the setup / status / troubleshooting app.

Alerting is done entirely by the alert service (healthchecks.io, or a self-hosted Healthchecks server):
each device checks in every minute, and the service emails (or pushes) when check-ins stop. This app:
  * configures devices over USB and installs their firmware (see ui.py),
  * creates/updates/pauses the service's checks (arm / disarm) and shows their status,
  * shows live heartbeats from devices on this network, for troubleshooting only (no alerts).
"""
from __future__ import annotations

import threading
from dataclasses import replace
from datetime import datetime

from PySide6.QtCore import QObject, QTimer, Signal

from . import cloud, config, protocol
from .config import AppConfig, DeviceConfig
from .eventlog import EventLog
from .listener import UdpListener
from .monitor import Monitor


def local_timeout(interval_s: int) -> int:
    """How long without a heartbeat before the live view shows a device as 'not heard'."""
    return max(30, 3 * interval_s)


class _Bridge(QObject):
    """Carries callbacks from worker threads onto the Qt main thread."""
    datagram = Signal(bytes, str)
    listener_error = Signal(str)
    cloud_result = Signal(object)         # {mac: cloud.sync_device() result}
    test_result = Signal(str, str)        # mac, error ("" = sent)


class Controller(QObject):
    devices_changed = Signal()
    cloud_changed = Signal()
    status = Signal(str)

    def __init__(self):
        super().__init__()
        self.cfg: AppConfig = config.load()
        self.log = EventLog(config.log_path())
        # Heartbeats are shown for troubleshooting only, so they aren't authenticated and stale
        # counters aren't rejected (a device whose settings were erased restarts its counter).
        self.monitor = Monitor(low_rssi_dbm=self.cfg.low_rssi_dbm, enforce_counter=False)
        for mac, d in self.cfg.devices.items():
            self.monitor.add_device(mac, d.name, local_timeout(d.interval_s))
        self.unpaired: dict[str, tuple[str, str, datetime]] = {}   # mac → (name, ip, last seen)
        self.listener_ok = False

        # The only secret: one keychain read per launch, and only once cloud alerts are connected.
        self.cloud_key: str | None = config.get_cloud_key() if self.cfg.cloud_enabled else None
        self.cloud_state: dict[str, dict] = {}       # mac → last sync_device() result
        self._cloud_busy = False
        self._cloud_again = False

        self._bridge = _Bridge()
        self._bridge.datagram.connect(self._on_datagram)
        self._bridge.listener_error.connect(self.status.emit)
        self._bridge.cloud_result.connect(self._on_cloud_result)
        self._bridge.test_result.connect(self._on_test_result)
        self.listener = UdpListener(self._bridge.datagram.emit, self._bridge.listener_error.emit)

        self._tick_timer = QTimer(self)
        self._tick_timer.timeout.connect(self._tick)
        self._cloud_timer = QTimer(self)
        self._cloud_timer.timeout.connect(self.cloud_sync)

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        try:
            self.listener.start()
            self.listener_ok = True
        except OSError as e:
            self.status.emit(f"Live heartbeats unavailable (UDP port {protocol.UDP_PORT}: {e}). "
                             "Cloud alerts are not affected.")
        self._tick_timer.start(1000)
        self._cloud_timer.start(60_000)
        if self.cfg.cloud_enabled and not self.cloud_key:
            self.status.emit(f"The {self.service_name()} API key could not be read from the keychain. Open "
                             "Alerts… to reconnect. Alerts themselves keep working.")
        self.cloud_sync()

    def shutdown(self) -> None:
        self.listener.stop()
        self.log.close()

    # ------------------------------------------------------------ live heartbeats (display only)

    def _on_datagram(self, data: bytes, ip: str) -> None:
        try:
            hb = protocol.decode_unverified(data)
        except protocol.PacketError:
            return
        if hb.mac not in self.cfg.devices:
            first = hb.mac not in self.unpaired
            self.unpaired[hb.mac] = (hb.name, ip, datetime.now())
            if first:
                self.devices_changed.emit()
            return
        self.monitor.on_heartbeat(hb)
        self.devices_changed.emit()

    def _tick(self) -> None:
        self.monitor.tick()                # state only; the app raises no alerts itself
        self.devices_changed.emit()

    # ------------------------------------------------------------ arm / disarm

    def set_device_armed(self, mac: str, armed: bool) -> None:
        d = self.cfg.devices.get(mac)
        if not d or d.armed == armed:
            return
        d.armed = armed
        config.save(self.cfg)
        self.log.write("ARMED" if armed else "DISARMED",
                       f"\u201c{d.name}\u201d: " + ("alerts on" if armed else
                                                    f"alerts paused on {self.service_name()} until re-armed"))
        self.devices_changed.emit()
        self.cloud_sync()                  # pause / resume its check

    def set_all_armed(self, armed: bool) -> None:
        changed = [d for d in self.cfg.devices.values() if d.armed != armed]
        if not changed:
            return
        for d in changed:
            d.armed = armed
        config.save(self.cfg)
        self.log.write("ARMED" if armed else "DISARMED",
                       "All devices: " + ("alerts on" if armed else f"alerts paused on {self.service_name()} until re-armed"))
        self.devices_changed.emit()
        self.cloud_sync()

    def armed_counts(self) -> tuple[int, int]:
        """(armed devices, all devices)"""
        devs = self.cfg.devices.values()
        return sum(1 for d in devs if d.armed), len(self.cfg.devices)

    # ------------------------------------------------------------ devices

    def pair_device(self, mac: str, name: str, interval_s: int, alert_after_s: int,
                    cloud_result: dict | None = None) -> None:
        cr = cloud_result or {}
        old = self.cfg.devices.get(mac)
        self.cfg.devices[mac] = DeviceConfig(mac=mac, name=name, threshold_s=alert_after_s,
                                             armed=old.armed if old else True,
                                             interval_s=interval_s,
                                             paired_at=datetime.now().isoformat(timespec="seconds"),
                                             cloud_uuid=cr.get("uuid", ""),
                                             cloud_ping_url=cr.get("ping_url", ""),
                                             cloud_on_device=bool(cr.get("ping_url")))
        if cr:
            self.cloud_state[mac] = cr
        config.save(self.cfg)
        self.monitor.remove_device(mac)
        self.monitor.add_device(mac, name, local_timeout(interval_s))
        self.unpaired.pop(mac, None)
        self.log.write("DEVICE ADDED", f"“{name}” ({mac}); cloud alert after "
                                       f"{alert_after_s // 60} min without a check-in")
        self.devices_changed.emit()

    def update_device(self, mac: str, name: str, alert_after_s: int) -> None:
        d = self.cfg.devices.get(mac)
        if not d:
            return
        self.cfg.devices[mac] = replace(d, name=name, threshold_s=alert_after_s)
        config.save(self.cfg)
        st = self.monitor.devices.get(mac)
        if st:
            st.name = name
        self.devices_changed.emit()
        self.cloud_sync()                  # rename / new alert delay on the check

    def forget_device(self, mac: str) -> None:
        d = self.cfg.devices.pop(mac, None)
        if not d:
            return
        config.save(self.cfg)
        self.monitor.remove_device(mac)
        self.cloud_state.pop(mac, None)
        if d.cloud_uuid and self.cloud_key:
            self._cloud_delete([d.cloud_uuid])
        self.log.write("DEVICE REMOVED", f"“{d.name}” ({mac})")
        self.devices_changed.emit()

    # ------------------------------------------------------------ test alert

    def send_test_alert(self, mac: str) -> str | None:
        """Make the alert service send a real DOWN alert for this device (UP follows at its next check-in).
        Returns an error message, or None if the request was started."""
        d = self.cfg.devices.get(mac)
        if not self.cloud_enabled():
            return "Cloud alerts aren't connected yet. Click Cloud alerts… first."
        if d and not d.armed:
            return f"\u201c{d.name}\u201d is disarmed (its alerts are paused). Arm it first."
        if not d or not d.cloud_ping_url or not d.cloud_on_device:
            return "This device isn't set up for cloud alerts yet. Plug it in by USB to finish its setup."
        url, label = d.cloud_ping_url, self.service_name()

        def work():
            try:
                cloud.send_fail_ping(url, "Test alert sent from the Wattchdog app", label)
                self._bridge.test_result.emit(mac, "")
            except cloud.CloudError as e:
                self._bridge.test_result.emit(mac, str(e))
        threading.Thread(target=work, name="test-alert", daemon=True).start()
        return None

    def _on_test_result(self, mac: str, error: str) -> None:
        d = self.cfg.devices.get(mac)
        name = d.name if d else mac
        if error:
            self.status.emit(f"Test alert failed: {error}")
            return
        self.log.write("TEST ALERT", f"Asked {self.service_name()} to alert for “{name}”; an UP alert "
                                     "follows at its next check-in (within a minute)")
        self.status.emit(f"Test alert sent for “{name}”. Expect a DOWN email now and an UP email "
                         "within about a minute.")
        QTimer.singleShot(5000, self.cloud_sync)

    # ------------------------------------------------------------ cloud (alert service)

    def cloud_enabled(self) -> bool:
        return bool(self.cfg.cloud_enabled and self.cloud_key)

    def service_name(self) -> str:
        """"healthchecks.io" or the custom server's host name, for messages."""
        return cloud.service_label(self.cfg.cloud_server)

    def service_url(self) -> str:
        return cloud.site_root(self.cfg.cloud_server)

    def _hc(self) -> cloud.Healthchecks:
        return cloud.Healthchecks(self.cloud_key or "", server=self.cfg.cloud_server)

    @staticmethod
    def cloud_test_key(api_key: str, server: str = "") -> list[dict]:
        """Blocking; run off the UI thread. Validates the server and key, returns the project's integrations."""
        if server:
            problem = cloud.device_trust_problem(server)
            if problem:
                raise cloud.CloudError(problem)
        return cloud.Healthchecks(api_key, server=server).list_channels()

    def cloud_connect(self, api_key: str, server: str = "") -> None:
        config.set_cloud_key(api_key)
        self.cloud_key = api_key
        self.cfg.cloud_server = server
        self.cfg.cloud_enabled = True
        config.save(self.cfg)
        self.log.write("CLOUD", f"Connected to {self.service_name()}")
        self.cloud_changed.emit()
        self.cloud_sync()

    def cloud_disconnect(self) -> None:
        uuids = [d.cloud_uuid for d in self.cfg.devices.values() if d.cloud_uuid]
        if uuids and self.cloud_key:
            self._cloud_delete(uuids)
        for d in self.cfg.devices.values():
            d.cloud_uuid, d.cloud_ping_url, d.cloud_on_device = "", "", False
        self.cfg.cloud_enabled = False
        self.cloud_key = None
        self.cloud_state.clear()
        config.save(self.cfg)
        config.delete_cloud_key()
        self.log.write("CLOUD", f"Disconnected from {self.service_name()}; no alerts will be sent")
        self.cloud_changed.emit()
        self.devices_changed.emit()

    def cloud_prepare(self, mac: str, name: str, alert_after_s: int) -> dict:
        """Blocking; run off the UI thread. Ensures a check exists for a device being configured."""
        if not self.cloud_enabled():
            return {}
        d = self.cfg.devices.get(mac)
        return cloud.sync_device(self._hc(), name, alert_after_s,
                                 d.cloud_uuid if d else "", d.armed if d else True)

    def cloud_mark_on_device(self, mac: str, result: dict) -> None:
        d = self.cfg.devices.get(mac)
        if not d or "ping_url" not in result:
            return
        d.cloud_uuid, d.cloud_ping_url, d.cloud_on_device = result["uuid"], result["ping_url"], True
        self.cloud_state[mac] = result
        config.save(self.cfg)
        self.log.write("CLOUD", f"Cloud check-in set up on “{d.name}” ({mac})")
        self.devices_changed.emit()

    def cloud_sync(self) -> None:
        """Create/update/pause checks to match settings and refresh their status (background)."""
        if not self.cloud_enabled() or not self.cfg.devices:
            return
        if self._cloud_busy:
            self._cloud_again = True
            return
        self._cloud_busy = True
        jobs = [(mac, d.name, d.threshold_s, d.cloud_uuid, d.armed) for mac, d in self.cfg.devices.items()]
        hc = self._hc()

        def work():
            self._bridge.cloud_result.emit({mac: cloud.sync_device(hc, name, thr, uuid, armed)
                                            for mac, name, thr, uuid, armed in jobs})
        threading.Thread(target=work, name="cloud-sync", daemon=True).start()

    def _on_cloud_result(self, results: dict) -> None:
        self._cloud_busy = False
        changed = False
        for mac, r in results.items():
            d = self.cfg.devices.get(mac)
            if d is None:
                if r.get("created"):             # device was removed while syncing
                    self._cloud_delete([r["uuid"]])
                continue
            if "uuid" in r and (r["uuid"] != d.cloud_uuid or r["ping_url"] != d.cloud_ping_url):
                d.cloud_uuid, d.cloud_ping_url, d.cloud_on_device = r["uuid"], r["ping_url"], False
                changed = True
            prev = self.cloud_state.get(mac, {}).get("status")
            new = r.get("status")
            if (new == "down" and prev in ("up", "grace", "new")) or (new == "up" and prev == "down"):
                self.log.write("CLOUD DOWN" if new == "down" else "CLOUD UP",
                               f"“{d.name}” " + (f"stopped checking in; {self.service_name()} is alerting"
                                                           if new == "down" else "is checking in again"))
            self.cloud_state[mac] = r
        if changed:
            config.save(self.cfg)
        self.devices_changed.emit()
        if self._cloud_again:
            self._cloud_again = False
            self.cloud_sync()

    def _cloud_delete(self, uuids: list[str]) -> None:
        hc = self._hc()

        def work():
            for u in uuids:
                try:
                    hc.delete_check(u)
                except cloud.CloudError:
                    pass                         # best effort; the check can be deleted on the website
        threading.Thread(target=work, name="cloud-delete", daemon=True).start()
