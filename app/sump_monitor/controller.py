"""Application core: wires the listener, monitor, log, alerts and email queue together."""
from __future__ import annotations

import socket
import threading
from dataclasses import replace
from datetime import datetime, timedelta

from PySide6.QtCore import QObject, QTimer, Signal

from . import cloud, config, protocol
from .config import AppConfig, DeviceConfig
from .emailer import EmailQueue, SmtpSettings, smtp_send
from .eventlog import EventLog
from .listener import UdpListener
from .messages import alert_text, fmt_duration, log_line
from .monitor import LOST, Event, Monitor
from .power import PowerGuard

SIMULATED_OUTAGE_S = 15


class _Bridge(QObject):
    """Carries callbacks from worker threads onto the Qt main thread."""
    datagram = Signal(bytes, str)
    email_result = Signal(bool, str)
    listener_error = Signal(str)
    cloud_result = Signal(object)         # {mac: sync_device() result}


class Controller(QObject):
    devices_changed = Signal()
    armed_changed = Signal(bool)
    alert = Signal(str, str, bool)        # title, text, is_lost
    notify = Signal(str, str)             # title, text → desktop notification
    status = Signal(str)
    simulation_running = Signal(bool)
    cloud_changed = Signal()

    def __init__(self):
        super().__init__()
        self.cfg: AppConfig = config.load()
        self.log = EventLog(config.log_path())
        self.monitor = Monitor(low_rssi_dbm=self.cfg.low_rssi_dbm)
        self.unpaired: dict[str, tuple[str, str, datetime]] = {}   # mac → (name, ip, last seen)
        self.bad_signatures = 0
        self.listener_ok = False
        self._simulating = False
        self.power = PowerGuard()

        self._keys: dict[str, bytes] = {}
        self.needs_repair: set[str] = set()    # paired, but the pairing key is missing/unreadable
        for mac, d in self.cfg.devices.items():
            key = config.get_pairing_key(mac)
            if key:
                self._keys[mac] = key
                self.monitor.add_device(mac, d.name, d.threshold_s, (d.last_boot, d.last_seq))
            else:
                # Without its key we can't verify its heartbeats; don't report it as "lost".
                self.needs_repair.add(mac)
        self._smtp_password = config.get_smtp_password(self.cfg.smtp_sender) or ""
        self.cloud_key: str | None = config.get_cloud_key() if self.cfg.cloud_enabled else None
        self.cloud_state: dict[str, dict] = {}       # mac → last sync_device() result
        self._cloud_busy = False
        self._cloud_again = False

        self._bridge = _Bridge()
        self._bridge.datagram.connect(self._on_datagram)
        self._bridge.email_result.connect(self._on_email_result)
        self._bridge.listener_error.connect(self.status.emit)
        self._bridge.cloud_result.connect(self._on_cloud_result)

        self.emails = EmailQueue(config.email_queue_path(), self.smtp_settings,
                                 self._bridge.email_result.emit)
        self.listener = UdpListener(self._bridge.datagram.emit, self._bridge.listener_error.emit)

        self._tick_timer = QTimer(self)
        self._tick_timer.timeout.connect(self._tick)
        self._persist_timer = QTimer(self)
        self._persist_timer.timeout.connect(self._persist_counters)
        self._cloud_timer = QTimer(self)
        self._cloud_timer.timeout.connect(self.cloud_sync)

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        self.power.apply(self.cfg.keep_awake)
        try:
            self.listener.start()
            self.listener_ok = True
        except OSError as e:
            self.status.emit(f"Cannot listen on UDP port {protocol.UDP_PORT}: {e}. "
                             "Is another copy of the app running?")
        self.emails.start()
        self._tick_timer.start(1000)
        self._persist_timer.start(60_000)
        self._cloud_timer.start(60_000)
        self.cloud_sync()
        if self.cfg.armed:
            self.log.write("STARTED", f"Monitor started (armed), watching {len(self.cfg.devices)} device(s)")
        if config.unreadable_secrets:
            what = []
            if any(a.startswith("smtp:") for a in config.unreadable_secrets):
                what.append("the Gmail app password (re-enter it in Settings)")
            if any(a.startswith("pairing:") for a in config.unreadable_secrets):
                what.append("device pairing keys (plug each device in by USB and configure it again)")
            if "healthchecks:api_key" in config.unreadable_secrets:
                what.append("the cloud alerts API key (reconnect in Cloud alerts)")
            self.status.emit("Saved secrets could not be read from the keychain: " + "; ".join(what) + ".")
        if self.emails.pending():
            self.status.emit(f"{self.emails.pending()} queued email(s) from a previous session will be retried.")

    def shutdown(self) -> None:
        self._persist_counters(force=True)
        self.listener.stop()
        self.emails.stop()
        self.power.release()
        self.log.close()

    # ------------------------------------------------------------ heartbeats

    def _on_datagram(self, data: bytes, ip: str) -> None:
        try:
            hb = protocol.decode(data, self._keys.get)
        except protocol.UnknownDevice as e:
            if e.mac in self.needs_repair:
                return                           # shown as "re-pair needed", not as a stranger
            first = e.mac not in self.unpaired
            self.unpaired[e.mac] = (e.name, ip, datetime.now())
            if first:
                self.devices_changed.emit()
            return
        except protocol.BadSignature:
            self.bad_signatures += 1
            return
        except protocol.PacketError:
            return
        accepted, events = self.monitor.on_heartbeat(hb)
        for ev in events:
            self._handle(ev)
        if accepted:
            self.devices_changed.emit()

    def _tick(self) -> None:
        for ev in self.monitor.tick():
            self._handle(ev)
        self.devices_changed.emit()

    def _persist_counters(self, force: bool = False) -> None:
        dirty = False
        for mac, st in self.monitor.devices.items():
            d = self.cfg.devices.get(mac)
            if d and st.counter_dirty:
                d.last_boot, d.last_seq = st.last_counter
                st.counter_dirty = False
                dirty = True
        if dirty or force:
            config.save(self.cfg)

    # ------------------------------------------------------------ events & alerts

    def _handle(self, ev: Event) -> None:
        if not self.cfg.armed:
            return                       # state is still tracked; nothing is logged or alerted
        tag, msg = log_line(ev)
        self.log.write(tag, msg)
        if ev.kind in ("lost", "restored"):
            text = alert_text(ev)
            self.notify.emit(text.title, text.short)
            self.alert.emit(text.title, text.short, ev.kind == "lost")
            host = socket.gethostname()
            self.emails.enqueue(text.title, f"{text.detail}\n\n— Sump Pump Monitor on {host}\n")

    def set_armed(self, armed: bool) -> None:
        if armed == self.cfg.armed:
            return
        self.cfg.armed = armed
        config.save(self.cfg)
        self.log.write("ARMED" if armed else "DISARMED",
                       "Monitoring armed: alerts enabled" if armed else
                       "Monitoring disarmed: no logging or alerts until re-armed")
        self.armed_changed.emit(armed)
        self.cloud_sync()                # pause/resume the cloud checks to match
        if armed:
            # Anything already down while disarmed gets alerted now rather than silently ignored.
            now, wall = self.monitor.clock(), self.monitor.wall()
            for d in self.monitor.lost_devices():
                ref = d.last_seen_mono if d.last_seen_mono is not None else d.since_mono
                self._handle(Event(kind="lost", mac=d.mac, name=d.name, when=wall,
                                   last_heartbeat=d.last_seen_wall, last_uptime_ms=d.last_uptime_ms,
                                   outage_s=now - ref))

    def simulate_outage(self) -> str | None:
        """Run the full lost → restored alert path with [TEST] events. Returns an error message or None."""
        if self._simulating:
            return "A simulated outage is already running."
        if not self.cfg.armed:
            return "The system is disarmed. Arm it first; when disarmed, no alerts are sent."
        dev = next(iter(sorted(self.cfg.devices.values(), key=lambda d: d.name.lower())), None)
        mac, name = (dev.mac, dev.name) if dev else ("00:00:00:00:00:00", "Test device")
        st = self.monitor.devices.get(mac)
        last_hb = (st.last_seen_wall if st and st.last_seen_wall
                   else datetime.now() - timedelta(seconds=(dev.threshold_s if dev else 90)))
        last_up = st.last_uptime_ms if st and st.last_uptime_ms is not None else 123_456_789
        self._simulating = True
        self.simulation_running.emit(True)
        self._handle(Event(kind="lost", mac=mac, name=name, when=datetime.now(), last_heartbeat=last_hb,
                           last_uptime_ms=last_up, outage_s=(datetime.now() - last_hb).total_seconds(),
                           test=True))

        def restore():
            self._simulating = False
            self.simulation_running.emit(False)
            self._handle(Event(kind="restored", mac=mac, name=name, when=datetime.now(),
                               last_heartbeat=last_hb, uptime_ms=SIMULATED_OUTAGE_S * 1000 - 3000,
                               outage_s=(datetime.now() - last_hb).total_seconds(),
                               rebooted=True, test=True))
        QTimer.singleShot(SIMULATED_OUTAGE_S * 1000, restore)
        return None

    def _on_email_result(self, ok: bool, message: str) -> None:
        self.log.write("EMAIL SENT" if ok else "EMAIL FAILED", message)
        self.devices_changed.emit()

    # ------------------------------------------------------------ settings

    def smtp_settings(self) -> SmtpSettings:
        # Called from the email thread; reads plain attributes only.
        return SmtpSettings(self.cfg.smtp_sender, self._smtp_password, self.cfg.recipient_list())

    def has_smtp_password(self) -> bool:
        return bool(self._smtp_password)

    def save_settings(self, recipients: str, sender: str, password: str | None, keep_awake: bool) -> None:
        sender = sender.strip()
        if sender.lower() != self.cfg.smtp_sender.lower() and password is None:
            password = config.get_smtp_password(sender) or ""
        if password is not None:
            password = password.strip()
            if password:
                config.set_smtp_password(sender, password)
            self._smtp_password = password
        self.cfg.recipients = recipients.strip()
        self.cfg.smtp_sender = sender
        if keep_awake != self.cfg.keep_awake:
            self.cfg.keep_awake = keep_awake
            self.power.apply(keep_awake)
        config.save(self.cfg)
        self.emails.retry_now()

    @staticmethod
    def send_test_email(settings: SmtpSettings) -> None:
        """Blocking; run off the UI thread. Raises on failure."""
        smtp_send(settings, "Sump pump monitor: test email",
                  "This is a test email from Sump Pump Monitor. Email alerts are working.\n")

    # ------------------------------------------------------------ devices

    def pair_device(self, mac: str, name: str, interval_s: int, threshold_s: int, key: bytes,
                    cloud_result: dict | None = None) -> None:
        config.set_pairing_key(mac, key)
        self._keys[mac] = key
        cr = cloud_result or {}
        self.cfg.devices[mac] = DeviceConfig(mac=mac, name=name, threshold_s=threshold_s,
                                             interval_s=interval_s,
                                             paired_at=datetime.now().isoformat(timespec="seconds"),
                                             cloud_uuid=cr.get("uuid", ""),
                                             cloud_ping_url=cr.get("ping_url", ""),
                                             cloud_on_device=bool(cr.get("ping_url")))
        if cr:
            self.cloud_state[mac] = cr
        config.save(self.cfg)
        self.monitor.add_device(mac, name, threshold_s, (0, -1))   # new key → new counter history
        self.needs_repair.discard(mac)
        self.unpaired.pop(mac, None)
        if self.cfg.armed:
            self.log.write("DEVICE PAIRED", f"Paired “{name}” ({mac}); heartbeat every {interval_s}s, "
                                            f"alert after {fmt_duration(threshold_s)} without one")
        self.devices_changed.emit()

    def update_device(self, mac: str, name: str, threshold_s: int) -> None:
        d = self.cfg.devices.get(mac)
        if not d:
            return
        self.cfg.devices[mac] = replace(d, name=name, threshold_s=threshold_s)
        config.save(self.cfg)
        st = self.monitor.devices.get(mac)
        if st:
            st.name, st.threshold_s = name, threshold_s
        self.devices_changed.emit()
        self.cloud_sync()                # rename / new grace period on the cloud check

    def forget_device(self, mac: str) -> None:
        d = self.cfg.devices.pop(mac, None)
        if not d:
            return
        config.save(self.cfg)
        config.delete_pairing_key(mac)
        self._keys.pop(mac, None)
        self.needs_repair.discard(mac)
        self.cloud_state.pop(mac, None)
        if d.cloud_uuid and self.cloud_key:
            self._cloud_delete([d.cloud_uuid])
        self.monitor.remove_device(mac)
        if self.cfg.armed:
            self.log.write("DEVICE REMOVED", f"Forgot “{d.name}” ({mac})")
        self.devices_changed.emit()

    def is_lost(self, mac: str) -> bool:
        st = self.monitor.devices.get(mac)
        return bool(st and st.state == LOST)

    # ------------------------------------------------------------ cloud check-in (healthchecks.io)

    def cloud_enabled(self) -> bool:
        return bool(self.cfg.cloud_enabled and self.cloud_key)

    @staticmethod
    def cloud_test_key(api_key: str) -> list[dict]:
        """Blocking; run off the UI thread. Validates the key, returns the project's integrations."""
        return cloud.Healthchecks(api_key).list_channels()

    def cloud_connect(self, api_key: str) -> None:
        config.set_cloud_key(api_key)
        self.cloud_key = api_key
        self.cfg.cloud_enabled = True
        config.save(self.cfg)
        if self.cfg.armed:
            self.log.write("CLOUD", "Cloud check-in alerts connected (healthchecks.io)")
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
        if self.cfg.armed:
            self.log.write("CLOUD", "Cloud check-in alerts turned off")
        self.cloud_changed.emit()
        self.devices_changed.emit()

    def cloud_prepare(self, mac: str, name: str, threshold_s: int) -> dict:
        """Blocking; run off the UI thread. Ensures a check exists for a device being configured."""
        if not self.cloud_enabled():
            return {}
        d = self.cfg.devices.get(mac)
        return cloud.sync_device(cloud.Healthchecks(self.cloud_key), name, threshold_s,
                                 d.cloud_uuid if d else "", self.cfg.armed)

    def cloud_mark_on_device(self, mac: str, result: dict) -> None:
        d = self.cfg.devices.get(mac)
        if not d or "ping_url" not in result:
            return
        d.cloud_uuid, d.cloud_ping_url, d.cloud_on_device = result["uuid"], result["ping_url"], True
        self.cloud_state[mac] = result
        config.save(self.cfg)
        if self.cfg.armed:
            self.log.write("CLOUD", f"Cloud check-in enabled on \u201c{d.name}\u201d ({mac})")
        self.devices_changed.emit()

    def cloud_sync(self) -> None:
        """Create/update/pause checks to match settings and refresh their status (background)."""
        if not self.cloud_enabled() or not self.cfg.devices:
            return
        if self._cloud_busy:
            self._cloud_again = True
            return
        self._cloud_busy = True
        jobs = [(mac, d.name, d.threshold_s, d.cloud_uuid) for mac, d in self.cfg.devices.items()]
        key, armed = self.cloud_key, self.cfg.armed

        def work():
            hc = cloud.Healthchecks(key)
            self._bridge.cloud_result.emit({mac: cloud.sync_device(hc, name, thr, uuid, armed)
                                            for mac, name, thr, uuid in jobs})
        threading.Thread(target=work, name="cloud-sync", daemon=True).start()

    def _on_cloud_result(self, results: dict) -> None:
        self._cloud_busy = False
        changed = False
        for mac, r in results.items():
            d = self.cfg.devices.get(mac)
            if d is None:
                if r.get("created"):             # device was forgotten while syncing
                    self._cloud_delete([r["uuid"]])
                continue
            if "uuid" in r and (r["uuid"] != d.cloud_uuid or r["ping_url"] != d.cloud_ping_url):
                d.cloud_uuid, d.cloud_ping_url, d.cloud_on_device = r["uuid"], r["ping_url"], False
                changed = True
            self.cloud_state[mac] = r
        if changed:
            config.save(self.cfg)
        self.devices_changed.emit()
        if self._cloud_again:
            self._cloud_again = False
            self.cloud_sync()

    def _cloud_delete(self, uuids: list[str]) -> None:
        key = self.cloud_key

        def work():
            hc = cloud.Healthchecks(key)
            for u in uuids:
                try:
                    hc.delete_check(u)
                except cloud.CloudError:
                    pass                         # best effort; the check can be deleted on the website
        threading.Thread(target=work, name="cloud-delete", daemon=True).start()
