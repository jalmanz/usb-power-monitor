"""Qt widgets: main window, dialogs, tray icon, USB device detection."""
from __future__ import annotations

import secrets
import sys
import threading
from datetime import datetime

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QDesktopServices, QFont, QIcon, QPainter, QPainterPath, QPixmap, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox,
    QSplitter,
    QSystemTrayIcon, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from . import APP_DISPLAY_NAME, config, firmware_bundle, serial_link
from . import cloud as cloud_mod
from .protocol import fingerprint
from .controller import SIMULATED_OUTAGE_S, Controller
from .emailer import SmtpSettings, describe_error
from .messages import fmt_duration, fmt_uptime
from .monitor import LOST, OK, WAITING
from .notify import desktop_notify

GREEN, RED, GREY, AMBER = "#2e9d4f", "#d23c3c", "#8a8f98", "#d08a12"


# ---------------------------------------------------------------- helpers

def make_icon(color: str) -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(2, 2, 60, 60)
    drop = QPainterPath()                     # water drop
    drop.moveTo(32, 12)
    drop.cubicTo(32, 12, 16, 32, 16, 40)
    drop.cubicTo(16, 49, 23, 54, 32, 54)
    drop.cubicTo(41, 54, 48, 49, 48, 40)
    drop.cubicTo(48, 32, 32, 12, 32, 12)
    p.setBrush(QColor("white"))
    p.drawPath(drop)
    p.end()
    return QIcon(pm)


class _Job(QObject):
    done = Signal(object)
    failed = Signal(str)


_jobs: set[_Job] = set()


def run_async(fn, on_done=None, on_fail=None) -> None:
    """Run fn() on a thread; deliver the result/exception text back on the UI thread."""
    job = _Job()
    _jobs.add(job)
    if on_done:
        job.done.connect(on_done)
    if on_fail:
        job.failed.connect(on_fail)
    job.done.connect(lambda _=None: _jobs.discard(job))
    job.failed.connect(lambda _=None: _jobs.discard(job))

    def target():
        try:
            result = fn()
        except Exception as e:  # noqa: BLE001
            job.failed.emit(str(e) or e.__class__.__name__)
        else:
            job.done.emit(result)
    threading.Thread(target=target, daemon=True).start()


def rssi_text(rssi: int | None) -> str:
    if rssi is None:
        return "—"
    q = "excellent" if rssi >= -55 else "good" if rssi >= -67 else "fair" if rssi >= -75 else \
        "weak" if rssi >= -80 else "very weak"
    return f"{rssi} dBm ({q})"


def ago(t: datetime | None) -> str:
    if t is None:
        return "never"
    return f"{t.strftime('%H:%M:%S')}  ({fmt_duration((datetime.now() - t).total_seconds())} ago)"


# ---------------------------------------------------------------- USB detection

class DeviceDetector(QObject):
    """Polls for ESP32-S3 serial ports and probes new ones for the sump monitor firmware."""
    detected = Signal(str, dict)          # port, hello response
    unknown = Signal(str)                 # ESP32 port that isn't running sump monitor firmware
    ports_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.found: dict[str, dict] = {}  # port → hello
        self._seen: set[str] = set()
        self.busy: set[str] = set()       # ports a dialog currently has open
        self._fails: dict[str, int] = {}  # consecutive failed probes per port
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.scan)
        self._timer.start(2000)

    def mark_seen(self, port: str) -> None:
        """A dialog already handled this port (e.g. just flashed it); don't treat it as a new plug-in."""
        self._seen.add(port)
        self._fails.pop(port, None)

    def scan(self) -> None:
        ports = set(serial_link.candidate_ports())
        gone = self._seen - ports
        if gone:
            for p in gone:
                self.found.pop(p, None)
                self._fails.pop(p, None)
            self._seen -= gone
            self.ports_changed.emit()
        for port in ports - self._seen - self.busy:
            self._seen.add(port)
            self._probe(port)

    def _probe(self, port: str) -> None:
        def work():
            link, hello = serial_link.open_device(port)
            link.close()
            return hello

        def ok(hello):
            self._fails.pop(port, None)
            self.found[port] = hello
            self.ports_changed.emit()
            self.detected.emit(port, hello)

        def fail(_msg):
            # Not our firmware, or still booting: re-probe once. Two failures in a row → report it.
            n = self._fails[port] = self._fails.get(port, 0) + 1
            if n == 2:
                self.unknown.emit(port)
            if n < 2:
                QTimer.singleShot(5000, lambda: self._seen.discard(port) if port not in self.found else None)
        run_async(work, ok, fail)


# ---------------------------------------------------------------- dialogs

class SettingsDialog(QDialog):
    def __init__(self, ctl: Controller, parent=None):
        super().__init__(parent)
        self.ctl = ctl
        self.setWindowTitle("Settings")
        self.setMinimumWidth(560)
        form = QFormLayout()

        self.recipients = QLineEdit(ctl.cfg.recipients)
        self.recipients.setPlaceholderText("you@example.com, partner@example.com")
        self.sender = QLineEdit(ctl.cfg.smtp_sender)
        self.sender.setPlaceholderText("yourname@gmail.com")
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText("Saved — leave blank to keep" if ctl.has_smtp_password()
                                         else "16-character Gmail app password")
        show = QCheckBox("Show")
        show.toggled.connect(lambda on: self.password.setEchoMode(
            QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        pw_row = QHBoxLayout()
        pw_row.addWidget(self.password)
        pw_row.addWidget(show)

        help_link = QLabel('<a href="https://myaccount.google.com/apppasswords">Create a Gmail app password</a>'
                           " (requires 2-Step Verification). Your normal Gmail password will not work.")
        help_link.setOpenExternalLinks(True)
        help_link.setWordWrap(True)

        form.addRow("Send alerts to:", self.recipients)
        form.addRow("Gmail sender address:", self.sender)
        form.addRow("Gmail app password:", pw_row)
        form.addRow("", help_link)
        self.keep_awake = QCheckBox("Keep this computer awake (recommended)")
        self.keep_awake.setChecked(ctl.cfg.keep_awake)
        self.keep_awake.setToolTip("A sleeping computer cannot notice an outage or send alerts. "
                                   "The screen can still turn off.")
        form.addRow("", self.keep_awake)

        self.test_btn = QPushButton("Send test email")
        self.test_btn.clicked.connect(self._test)
        self.test_status = QLabel("")
        self.test_status.setWordWrap(True)
        pending = ctl.emails.pending()
        self.queue_label = QLabel(f"{pending} alert email(s) waiting to be sent." if pending else "")
        retry = QPushButton("Retry queued emails now")
        retry.setVisible(pending > 0)
        retry.clicked.connect(lambda: (ctl.emails.retry_now(), self.queue_label.setText("Retrying…")))

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addLayout(form)
        row = QHBoxLayout()
        row.addWidget(self.test_btn)
        row.addWidget(retry)
        row.addStretch()
        lay.addLayout(row)
        lay.addWidget(self.test_status)
        lay.addWidget(self.queue_label)
        lay.addWidget(buttons)

    def _password_value(self) -> str | None:
        v = self.password.text().strip()
        return v or None

    def _test(self):
        pw = self._password_value()
        if pw is None:
            same = self.sender.text().strip().lower() == self.ctl.cfg.smtp_sender.lower()
            pw = (self.ctl.smtp_settings().password if same else config.get_smtp_password(self.sender.text())) or ""
        settings = SmtpSettings(self.sender.text().strip(), pw,
                                config.AppConfig(recipients=self.recipients.text()).recipient_list())
        if (problem := settings.problem()):
            self.test_status.setText(f"⚠ {problem}")
            return
        self.test_btn.setEnabled(False)
        self.test_status.setText("Sending…")

        def fail(msg):
            self.test_btn.setEnabled(True)
            self.test_status.setText(f"❌ Failed: {msg}")

        def work():
            try:
                Controller.send_test_email(settings)
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(describe_error(e)) from None

        run_async(work,
                  lambda _: (self.test_btn.setEnabled(True),
                             self.test_status.setText(f"✅ Sent to {', '.join(settings.recipients)}. "
                                                      "Check the inbox (and spam folder).")),
                  fail)

    def _save(self):
        self.ctl.save_settings(self.recipients.text(), self.sender.text(), self._password_value(),
                               self.keep_awake.isChecked())
        self.accept()


class FlashDialog(QDialog):
    """Installs the firmware bundled with the app onto a XIAO over USB (esptool in a child process)."""
    installed = Signal(str, dict)          # port, hello from the freshly flashed device

    def __init__(self, detector: DeviceDetector, port: str, current_version: int | None, parent=None):
        super().__init__(parent)
        self.detector, self.port = detector, port
        self.bundle = firmware_bundle.load_bundle()
        self.fresh = current_version is None   # not running our firmware → wipe the board first
        self.proc: QProcess | None = None
        self.parser: firmware_bundle.ProgressParser | None = None
        self._output: list[str] = []
        self.setWindowTitle("Install firmware")
        self.setMinimumWidth(520)

        if self.fresh:
            what = ("This installs the Sump Pump Monitor software on the board connected to "
                    f"<b>{port}</b>.<br><br><b>Anything currently on that board will be erased.</b> "
                    "Only continue if this is the XIAO ESP32-S3 you want to use as a sump pump monitor.")
        else:
            new = self.bundle.version if self.bundle else "?"
            change = (f"reinstalls firmware version {new} on" if current_version == new else
                      f"updates firmware version {current_version} to version {new} on")
            what = (f"This {change} the sump monitor on <b>{port}</b>.<br>"
                    "Its WiFi settings and pairing are kept.")
        intro = QLabel(what + "<br><br>Keep the device plugged in until this finishes (about 30 seconds).")
        intro.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.status = QLabel("Ready.")
        self.status.setWordWrap(True)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setVisible(False)
        self.details.setMinimumHeight(160)
        self.details.setFont(QFont("Menlo" if sys.platform == "darwin" else "Consolas"))
        show = QCheckBox("Show details")
        show.toggled.connect(self.details.setVisible)

        self.buttons = QDialogButtonBox()
        self.start_btn = self.buttons.addButton("Install" if self.fresh else "Update",
                                                QDialogButtonBox.ButtonRole.AcceptRole)
        self.close_btn = self.buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        self.start_btn.clicked.connect(self._start)
        self.close_btn.clicked.connect(self.reject)
        if self.bundle is None:
            self.start_btn.setEnabled(False)
            self.status.setText("❌ This copy of the app doesn't include firmware files.")

        lay = QVBoxLayout(self)
        lay.addWidget(intro)
        lay.addWidget(self.bar)
        lay.addWidget(self.status)
        lay.addWidget(show)
        lay.addWidget(self.details)
        lay.addWidget(self.buttons)

    def _start(self):
        assert self.bundle
        self.detector.busy.add(self.port)
        self.start_btn.setEnabled(False)
        self.close_btn.setEnabled(False)
        self.parser = firmware_bundle.ProgressParser(self.bundle)
        self._output.clear()
        self.details.clear()
        self.bar.setValue(0)
        self.status.setText(self.parser.status)
        cmd = firmware_bundle.self_command() + ["--esptool"] + \
            firmware_bundle.esptool_args(self.bundle, self.port, erase_all=self.fresh)
        self.proc = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUNBUFFERED", "1")
        self.proc.setProcessEnvironment(env)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(self._finished)
        self.proc.errorOccurred.connect(lambda _e: self._finished(-1, None))
        self.proc.start(cmd[0], cmd[1:])

    def _read(self):
        data = bytes(self.proc.readAllStandardOutput()).decode(errors="replace")
        for line in data.replace("\r", "\n").splitlines():
            if not line.strip():
                continue
            self._output.append(line)
            if not line.lstrip().startswith("Writing at"):     # keep the details pane readable
                self.details.appendPlainText(line)
            self.parser.feed(line)
        self.bar.setValue(int(self.parser.percent))
        if self.parser.status:
            self.status.setText(self.parser.status)

    def _finished(self, code, _status=None):
        if self.proc is None:
            return
        self.proc = None
        if code != 0:
            self.detector.busy.discard(self.port)
            self.status.setText("❌ " + self._explain_failure())
            self.start_btn.setText("Try again")
            self.start_btn.setEnabled(True)
            self.close_btn.setEnabled(True)
            return
        self.bar.setValue(100)
        self.status.setText("Installed. Waiting for the device to restart…")
        QTimer.singleShot(2500, self._confirm)

    def _explain_failure(self) -> str:
        out = "\n".join(self._output[-40:]).lower()
        if "resource busy" in out or "could not open port" in out or "permission denied" in out:
            return ("The device is in use by another program (for example a serial monitor). Close it, "
                    "then try again.")
        if "failed to connect" in out or "no serial data received" in out or "wrong boot mode" in out:
            return ("Could not start the installer on the board. Unplug the XIAO, hold its small "
                    "“B” (BOOT) button while plugging it back in, release the button, then click "
                    "Try again.")
        if "chip" in out and "esp32-s3" not in out and "not" in out:
            return "This board isn't an ESP32-S3. The sump monitor needs a Seeed XIAO ESP32-S3."
        last = next((ln for ln in reversed(self._output) if ln.strip()), "unknown error")
        return f"Installation failed: {last.strip()}"

    def _confirm(self, attempt: int = 0):
        want = self.bundle.version

        def probe():
            for port in [self.port] + [p for p in serial_link.candidate_ports() if p != self.port]:
                try:
                    link, hello = serial_link.open_device(port)
                    link.close()
                    return port, hello
                except Exception:  # noqa: BLE001 — still restarting, try the next port / attempt
                    continue
            raise RuntimeError("no response")

        def ok(res):
            port, hello = res
            self.detector.busy.discard(self.port)
            self.detector.mark_seen(port)
            self.detector.found[port] = hello
            self.close_btn.setEnabled(True)
            self.close_btn.setText("Close")
            if hello.get("ver") == want:
                self.status.setText(f"✅ Sump monitor firmware version {want} is installed and running.")
                self.installed.emit(port, hello)
            else:
                self.status.setText(f"⚠ The device restarted but reports version {hello.get('ver')}.")

        def fail(_msg):
            if attempt < 4:
                QTimer.singleShot(2000, lambda: self._confirm(attempt + 1))
                return
            self.detector.busy.discard(self.port)
            self.close_btn.setEnabled(True)
            self.close_btn.setText("Close")
            self.status.setText("Installed, but the device didn't answer afterwards. Unplug it and plug it "
                                "back in.")
        run_async(probe, ok, fail)

    def reject(self):
        if self.proc is not None:
            return                       # never interrupt a flash in progress
        self.detector.busy.discard(self.port)
        super().reject()

    def closeEvent(self, event):
        if self.proc is not None:
            event.ignore()
            return
        super().closeEvent(event)


class CloudSetupDialog(QDialog):
    """Step-by-step setup of healthchecks.io cloud check-in, written for non-technical users."""

    def __init__(self, ctl: Controller, parent=None):
        super().__init__(parent)
        self.ctl = ctl
        self.setWindowTitle("Cloud backup alerts")
        self.setMinimumWidth(600)
        lay = QVBoxLayout(self)

        intro = QLabel(
            "<h3>Get alerted even when the power or internet is out at home</h3>"
            "Your sump monitor device checks in with the free <b>healthchecks.io</b> service every minute. "
            "If the check-ins stop for about 3 minutes — because the sump pump controller lost power, "
            "the <b>whole house</b> lost power, or the home internet is down — healthchecks.io emails you. "
            "This works even when this computer is off or has no power.")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        self.connected_box = QWidget()
        cl = QVBoxLayout(self.connected_box)
        cl.setContentsMargins(0, 8, 0, 0)
        self.connected_label = QLabel()
        self.connected_label.setWordWrap(True)
        self.connected_label.setOpenExternalLinks(True)
        disconnect = QPushButton("Turn off cloud backup alerts…")
        disconnect.clicked.connect(self._disconnect)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(disconnect)
        cl.addWidget(self.connected_label)
        cl.addLayout(row)
        lay.addWidget(self.connected_box)

        self.setup_box = QWidget()
        sl = QVBoxLayout(self.setup_box)
        sl.setContentsMargins(0, 8, 0, 0)
        step1 = QLabel("<b>Step 1.</b> Create a free healthchecks.io account: on their website click "
                       "<b>Sign Up</b> (top right), enter the email address that should receive the "
                       "alerts, and open the sign-in link they email you.")
        step1.setWordWrap(True)
        b1 = QPushButton("Open healthchecks.io")
        b1.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(cloud_mod.SIGNUP_URL)))
        step2 = QLabel("<b>Step 2.</b> On healthchecks.io, open your project (it is called “My First "
                       "Project” unless you renamed it) and click <b>Settings</b> at the top. Under "
                       "<b>API Access</b>, click <b>Create API key</b>. Use the regular key, <i>not</i> the "
                       "read-only one, and copy it.")
        step2.setWordWrap(True)
        step3 = QLabel("<b>Step 3.</b> Paste the API key here and click Connect:")
        self.key_edit = QLineEdit()
        self.key_edit.setPlaceholderText("Paste API key")
        self.connect_btn = QPushButton("Connect")
        self.connect_btn.clicked.connect(self._connect)
        krow = QHBoxLayout()
        krow.addWidget(self.key_edit, 1)
        krow.addWidget(self.connect_btn)
        for w in (step1, b1, step2, step3):
            sl.addWidget(w, alignment=Qt.AlignmentFlag.AlignLeft if w is b1 else Qt.AlignmentFlag(0))
        sl.addLayout(krow)
        lay.addWidget(self.setup_box)

        self.status = QLabel()
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        lay.addWidget(close)
        ctl.devices_changed.connect(self._refresh)
        self._refresh()

    def _refresh(self):
        on = self.ctl.cloud_enabled()
        self.connected_box.setVisible(on)
        self.setup_box.setVisible(not on)
        if not on:
            return
        devs = list(self.ctl.cfg.devices.values())
        lines = []
        for d in devs:
            lines.append(f"• <b>{d.name}</b>: {cloud_text(self.ctl, d)}")
        need_usb = [d for d in devs if not d.cloud_on_device]
        text = ("✅ <b>Connected to healthchecks.io.</b> Alerts go to the email address of your "
                "healthchecks.io account (manage them at "
                "<a href='https://healthchecks.io/'>healthchecks.io</a>).<br><br>")
        text += "<br>".join(lines) if lines else "No devices paired yet."
        if need_usb:
            text += ("<br><br><b>Last step:</b> plug each device marked “plug in” into this computer "
                     "by USB once. The app will offer to finish the setup.")
        self.connected_label.setText(text)

    def _connect(self):
        key = self.key_edit.text().strip()
        if len(key) < 16:
            self.status.setText("⚠ That doesn't look like an API key. Copy the whole key from healthchecks.io.")
            return
        self.connect_btn.setEnabled(False)
        self.status.setText("Checking the key…")

        def ok(channels):
            self.connect_btn.setEnabled(True)
            self.ctl.cloud_connect(key)
            if channels:
                where = ", ".join(f"{c.get('kind', '')}: {c.get('name', '')}".strip(": ") for c in channels)
                self.status.setText(f"✅ Connected. Alerts will be sent via: {where}")
            else:
                self.status.setText(
                    "⚠ Connected, but your healthchecks.io project has no way to alert you yet. On "
                    "healthchecks.io open <b>Integrations</b>, add <b>Email</b> with your address, then click "
                    "Close here and reopen this window.")
            self._refresh()

        def fail(msg):
            self.connect_btn.setEnabled(True)
            self.status.setText(f"❌ Could not connect: {msg}")
        run_async(lambda: Controller.cloud_test_key(key), ok, fail)

    def _disconnect(self):
        if QMessageBox.question(
                self, "Turn off cloud backup alerts",
                "Stop cloud check-in alerts? This deletes the checks this app created on healthchecks.io. "
                "Alerts while the power or internet is out will no longer be sent.") \
                == QMessageBox.StandardButton.Yes:
            self.ctl.cloud_disconnect()
            self.status.setText("Cloud backup alerts are off.")
            self._refresh()


def cloud_text(ctl: Controller, d) -> str:
    """One-line cloud check-in status for a device."""
    if not ctl.cloud_enabled():
        return "Off"
    st = ctl.cloud_state.get(d.mac, {})
    if st.get("error"):
        return f"⚠ {st['error']}"
    if not d.cloud_uuid:
        return "Setting up…"
    if not d.cloud_on_device:
        return "Plug in by USB to finish setup"
    status = st.get("status")
    last = st.get("last_ping")
    age = ""
    if last:
        try:
            ts = datetime.fromisoformat(last.replace("Z", "+00:00"))
            age = f" ({fmt_duration((datetime.now(ts.tzinfo) - ts).total_seconds())} ago)"
        except ValueError:
            pass
    return {
        "up": f"✔ Checking in{age}",
        "grace": f"Late{age}",
        "down": "⚠ DOWN — alert sent",
        "paused": "Paused (disarmed)",
        "new": "Waiting for first check-in",
    }.get(status, "Checking…")


class EditDeviceDialog(QDialog):
    def __init__(self, ctl: Controller, mac: str, parent=None):
        super().__init__(parent)
        d = ctl.cfg.devices[mac]
        self.setWindowTitle(f"Device {mac}")
        form = QFormLayout(self)
        self.name = QLineEdit(d.name)
        self.name.setMaxLength(32)
        self.threshold = QSpinBox()
        # At least 3 heartbeats must be missed before alerting, or one dropped WiFi packet is an "outage".
        self.threshold.setRange(max(10, 3 * d.interval_s), 3600)
        self.threshold.setSuffix(" s")
        self.threshold.setValue(max(d.threshold_s, 3 * d.interval_s))
        self.threshold.setToolTip(f"Minimum {3 * d.interval_s} s: three missed heartbeats.")
        form.addRow("Name:", self.name)
        form.addRow("Alert after no heartbeat for:", self.threshold)
        note = QLabel(f"Device sends a heartbeat every {d.interval_s} s. To change that, plug the device into "
                      "this computer and use Configure device.")
        note.setWordWrap(True)
        form.addRow(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)


class ConfigureDeviceDialog(QDialog):
    """Writes WiFi/name/timing/pairing key over USB serial, verifies by read-back, then pairs."""

    def __init__(self, ctl: Controller, detector: DeviceDetector, port: str, hello: dict, parent=None):
        super().__init__(parent)
        self.ctl, self.detector, self.port, self.mac = ctl, detector, port, hello["mac"]
        self.link: serial_link.DeviceLink | None = None
        self._cancelled = False
        self.setWindowTitle("Configure sump monitor device")
        self.setMinimumWidth(500)
        detector.busy.add(port)

        paired = self.mac in ctl.cfg.devices
        intro = QLabel(f"<b>Device {self.mac}</b> on {port}<br>"
                       + ("Already paired with this computer — saving will update it and issue a new "
                          "pairing key." if paired else "Not yet paired with this computer."))
        intro.setWordWrap(True)

        form = QFormLayout()
        self.ssid = QLineEdit()
        self.ssid.setMaxLength(32)
        self.ssid.setPlaceholderText("Your home WiFi network name (2.4 GHz)")
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setMaxLength(63)
        show = QCheckBox("Show")
        show.toggled.connect(lambda on: self.password.setEchoMode(
            QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        pw_row = QHBoxLayout()
        pw_row.addWidget(self.password)
        pw_row.addWidget(show)
        self.name = QLineEdit(ctl.cfg.devices[self.mac].name if paired else "Basement sump pump")
        self.name.setMaxLength(32)
        self.interval = QSpinBox()
        self.interval.setRange(2, 300)
        self.interval.setSuffix(" s")
        self.interval.setValue(config.DEFAULT_INTERVAL_S)
        self.threshold = QSpinBox()
        self.threshold.setRange(10, 3600)
        self.threshold.setSuffix(" s")
        self.threshold.setValue(ctl.cfg.devices[self.mac].threshold_s if paired else config.DEFAULT_THRESHOLD_S)
        form.addRow("WiFi network (SSID):", self.ssid)
        form.addRow("WiFi password:", pw_row)
        form.addRow("Device name:", self.name)
        form.addRow("Heartbeat every:", self.interval)
        form.addRow("Alert after no heartbeat for:", self.threshold)

        self.status = QLabel("Reading current settings from the device…")
        self.status.setWordWrap(True)
        self.buttons = QDialogButtonBox()
        self.save_btn = self.buttons.addButton("Write to device", QDialogButtonBox.ButtonRole.AcceptRole)
        self.close_btn = self.buttons.addButton(QDialogButtonBox.StandardButton.Close)
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self._write)
        self.close_btn.clicked.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addWidget(intro)
        lay.addLayout(form)
        lay.addWidget(self.status)
        lay.addWidget(self.buttons)

        run_async(self._open_and_read, self._prefill, self._open_failed)

    # -- device I/O (worker threads)

    def _open_and_read(self):
        self.link, _ = serial_link.open_device(self.port)
        return self.link.get()

    def _prefill(self, info: dict):
        if info.get("ssid"):
            self.ssid.setText(info["ssid"])
        if info.get("pass_set"):
            self.password.setPlaceholderText("Leave blank to keep the current password")
        if info.get("int"):
            self.interval.setValue(int(info["int"]))
        if self.mac not in self.ctl.cfg.devices:
            if info.get("name") and info["name"] != "Sump pump controller":
                self.name.setText(info["name"])
            if info.get("thr"):
                self.threshold.setValue(int(info["thr"]))
        self._pass_set = bool(info.get("pass_set"))
        self._old_ssid = info.get("ssid", "")
        self.status.setText(f"Device WiFi status: {info.get('wifi')}." + (
            f" IP {info['ip']}, signal {rssi_text(info.get('rssi'))}." if info.get("ip") else ""))
        self.save_btn.setEnabled(True)

    def _open_failed(self, msg: str):
        self.status.setText(f"❌ Could not talk to the device: {msg}\nUnplug it, plug it back in, and try again.")

    def _write(self):
        ssid, name = self.ssid.text().strip(), self.name.text().strip()
        pw = self.password.text()
        interval, threshold = self.interval.value(), self.threshold.value()
        err = None
        if not ssid:
            err = "Enter the WiFi network name."
        elif not name or not name.isascii() or not name.isprintable():
            err = "Device name must be plain letters, numbers and punctuation."
        elif pw and not 8 <= len(pw) <= 63:
            err = "WiFi passwords are 8–63 characters."
        elif threshold < 3 * interval:
            err = (f"The alert delay should be at least 3× the heartbeat interval "
                   f"({3 * interval} s) so a few lost packets don't cause false alarms.")
        if err:
            self.status.setText(f"⚠ {err}")
            return
        if not pw and (not self._pass_set or ssid != self._old_ssid):
            if QMessageBox.question(self, "No password", f"Is “{ssid}” an open network with no "
                                    "password?") != QMessageBox.StandardButton.Yes:
                return
        password: str | None = pw if (pw or not self._pass_set or ssid != self._old_ssid) else None
        key = secrets.token_bytes(32)
        self.save_btn.setEnabled(False)
        self.status.setText("Writing settings and verifying…")

        def work():
            assert self.link
            cloud_res = self.ctl.cloud_prepare(self.mac, name, threshold)
            if cloud_res.get("error"):
                raise RuntimeError(f"cloud backup alerts: {cloud_res['error']}. Check your internet connection, "
                                   "or turn cloud backup alerts off.")
            serial_link.configure(self.link, ssid=ssid, password=password, name=name,
                                  interval_s=interval, threshold_s=threshold, key=key,
                                  ping_url=cloud_res.get("ping_url", ""))
            return cloud_res

        def written(cloud_res):
            self.ctl.pair_device(self.mac, name, interval, threshold, key, cloud_res)
            self.status.setText("✅ Settings saved and verified. Paired with this computer.\n"
                                "Waiting for the device to join WiFi…")
            run_async(lambda: serial_link.wait_for_wifi(self.link, 30, lambda: self._cancelled),
                      self._wifi_result, lambda m: self.status.setText(f"Saved and paired. ({m})"))

        def failed(msg):
            self.save_btn.setEnabled(True)
            self.status.setText(f"❌ Not saved: {msg}")
        run_async(work, written, failed)

    def _wifi_result(self, info: dict):
        if info.get("wifi") == "connected":
            self.status.setText(
                f"✅ Saved, verified and paired.\n✅ Connected to WiFi: IP {info.get('ip')}, "
                f"signal {rssi_text(info.get('rssi'))}."
                + ("\n✅ Cloud backup alerts are set up on this device." if self.ctl.cloud_enabled() else "")
                + "\n\nYou can now unplug the device and plug it into "
                "the sump pump controller's USB port. Its heartbeat will appear in the main window.")
        else:
            self.status.setText(
                "✅ Saved, verified and paired.\n⚠ The device has not joined WiFi yet. Check the network "
                "name and password. The ESP32 only supports 2.4 GHz WiFi (not 5 GHz-only networks).")
        self.save_btn.setEnabled(True)
        self.save_btn.setText("Write again")

    def done(self, r):
        self._cancelled = True
        link, self.link = self.link, None
        if link:
            link.close()
        self.detector.busy.discard(self.port)
        super().done(r)


# ---------------------------------------------------------------- main window

class MainWindow(QMainWindow):
    COLS = ["Device", "Status", "WiFi signal", "Last heartbeat", "ESP32 uptime", "Cloud backup", "MAC"]

    def __init__(self, ctl: Controller):
        super().__init__()
        self.ctl = ctl
        self.quitting = False
        self._told_tray = False
        self._popups: list[QMessageBox] = []
        self.setWindowTitle(APP_DISPLAY_NAME)
        self.resize(900, 620)
        self.icons = {k: make_icon(c) for k, c in (("ok", GREEN), ("lost", RED), ("off", GREY), ("wait", AMBER))}
        self.setWindowIcon(self.icons["ok"])

        # -- top bar
        self.arm_btn = QPushButton()
        self.arm_btn.setCheckable(True)
        self.arm_btn.setMinimumHeight(40)
        self.arm_btn.setMinimumWidth(170)
        f = QFont()
        f.setPointSize(f.pointSize() + 2)
        f.setBold(True)
        self.arm_btn.setFont(f)
        self.arm_btn.clicked.connect(self._toggle_armed)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.sim_btn = QPushButton("Simulate outage")
        self.sim_btn.setToolTip(f"Sends a [TEST] 'lost' alert now and a 'restored' alert {SIMULATED_OUTAGE_S} s "
                                "later: notification, popup, email and log.")
        self.sim_btn.clicked.connect(self._simulate)
        self.cfg_btn = QPushButton("Configure device…")
        self.cfg_btn.clicked.connect(self._configure_clicked)
        fw_btn = QPushButton("Install firmware…")
        fw_btn.setToolTip("Install or update the sump monitor software on a XIAO connected by USB")
        fw_btn.clicked.connect(self._install_firmware_clicked)
        cloud_btn = QPushButton("Cloud alerts…")
        cloud_btn.setToolTip("Alerts that still work when the house loses power or internet")
        cloud_btn.clicked.connect(lambda: CloudSetupDialog(ctl, self).exec())
        settings_btn = QPushButton("Settings…")
        settings_btn.clicked.connect(lambda: SettingsDialog(ctl, self).exec())
        top = QHBoxLayout()
        top.addWidget(self.arm_btn)
        top.addWidget(self.summary, 1)
        top.addWidget(self.sim_btn)
        top.addWidget(fw_btn)
        top.addWidget(self.cfg_btn)
        top.addWidget(cloud_btn)
        top.addWidget(settings_btn)

        # -- device table
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.doubleClicked.connect(self._edit_device)
        edit_btn = QPushButton("Edit…")
        edit_btn.clicked.connect(self._edit_device)
        forget_btn = QPushButton("Forget device")
        forget_btn.clicked.connect(self._forget_device)
        self.unpaired_label = QLabel()
        self.unpaired_label.setWordWrap(True)
        dev_buttons = QHBoxLayout()
        dev_buttons.addWidget(self.unpaired_label, 1)
        dev_buttons.addWidget(edit_btn)
        dev_buttons.addWidget(forget_btn)
        dev_box = QWidget()
        dl = QVBoxLayout(dev_box)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.addWidget(self.table)
        dl.addLayout(dev_buttons)

        # -- log
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setFont(QFont("Menlo" if sys.platform == "darwin" else "Consolas"))
        self.log_view.setPlainText("\n".join(ctl.log.tail()))
        self.log_view.moveCursor(QTextCursor.MoveOperation.End)
        open_folder = QPushButton("Open log folder")
        open_folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(config.data_dir()))))
        log_box = QWidget()
        ll = QVBoxLayout(log_box)
        ll.setContentsMargins(0, 0, 0, 0)
        log_hdr = QHBoxLayout()
        log_hdr.addWidget(QLabel(f"<b>Event log</b> — {config.log_path()}"), 1)
        log_hdr.addWidget(open_folder)
        ll.addLayout(log_hdr)
        ll.addWidget(self.log_view)

        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(dev_box)
        split.addWidget(log_box)
        split.setSizes([260, 340])

        central = QWidget()
        cl = QVBoxLayout(central)
        cl.addLayout(top)
        cl.addWidget(split, 1)
        self.setCentralWidget(central)

        # -- tray
        self.tray = QSystemTrayIcon(self.icons["ok"], self)
        menu = QMenu()
        menu.addAction("Show window", self.bring_to_front)
        self.tray_arm = QAction("Armed", menu, checkable=True)
        self.tray_arm.triggered.connect(lambda on: ctl.set_armed(on))
        menu.addAction(self.tray_arm)
        menu.addAction("Simulate outage", self._simulate)
        menu.addSeparator()
        menu.addAction("Quit", self.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: self.bring_to_front()
                                    if reason == QSystemTrayIcon.ActivationReason.Trigger
                                    and sys.platform != "darwin" else None)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

        # -- USB detection
        self.detector = DeviceDetector(self)
        self.detector.detected.connect(self._device_plugged)
        self.detector.unknown.connect(self._unknown_board)

        # -- controller signals
        ctl.log.add_listener(self._log_line_threadsafe)
        self._log_bridge = _LogBridge()
        self._log_bridge.line.connect(self._append_log)
        ctl.devices_changed.connect(self.refresh)
        ctl.armed_changed.connect(lambda _: self.refresh())
        ctl.alert.connect(self._popup)
        ctl.notify.connect(lambda t, m: desktop_notify(t, m, self.tray))
        ctl.status.connect(lambda m: self.statusBar().showMessage(m, 0))
        ctl.simulation_running.connect(lambda on: self.sim_btn.setEnabled(not on))
        ctl.cloud_changed.connect(self.refresh)
        self.refresh()

    # -- log
    def _log_line_threadsafe(self, line: str):
        self._log_bridge.line.emit(line)

    def _append_log(self, line: str):
        self.log_view.appendPlainText(line)

    # -- refresh
    def refresh(self):
        ctl = self.ctl
        armed = ctl.cfg.armed
        self.arm_btn.setChecked(armed)
        self.arm_btn.setText("● ARMED" if armed else "○ DISARMED")
        self.arm_btn.setStyleSheet(f"color: {GREEN if armed else GREY};")
        self.tray_arm.setChecked(armed)

        devs = sorted(ctl.cfg.devices.values(), key=lambda d: d.name.lower())
        self.table.setRowCount(len(devs))
        n_lost = n_wait = 0
        for row, d in enumerate(devs):
            st = ctl.monitor.devices.get(d.mac)
            state = st.state if st else WAITING
            if d.mac in ctl.needs_repair:
                status, color = "⚠ Re-pair needed: plug in by USB", AMBER
            elif state == LOST:
                n_lost += 1
                status, color = "⚠ POWER/HEARTBEAT LOST", RED
            elif state == OK:
                status, color = "✔ OK", GREEN
            else:
                n_wait += 1
                status, color = "Waiting for first heartbeat…", AMBER
            low = st and st.rssi is not None and st.rssi < ctl.cfg.low_rssi_dbm
            cells = [d.name, status, rssi_text(st.rssi if st else None),
                     ago(st.last_seen_wall if st else None),
                     fmt_uptime(st.last_uptime_ms) if st and st.last_uptime_ms is not None else "—",
                     cloud_text(ctl, d), d.mac]
            for col, text in enumerate(cells):
                item = self.table.item(row, col)
                if item is None:
                    item = QTableWidgetItem()
                    self.table.setItem(row, col, item)
                item.setText(text)
                item.setData(Qt.ItemDataRole.UserRole, d.mac)
                fg = color if col == 1 else (AMBER if col == 2 and low else None)
                if col == 5 and cells[5].startswith("⚠"):
                    fg = RED
                item.setForeground(QBrush(QColor(fg)) if fg else QBrush())
            if st and st.rejected:
                self.table.item(row, 1).setToolTip(f"{st.rejected} stale/replayed heartbeat(s) rejected")

        if not devs:
            summary = ("No devices paired yet. Plug the XIAO into this computer with a USB data cable "
                       "to configure it.")
        elif n_lost:
            summary = f"<b style='color:{RED}'>{n_lost} device(s) not sending heartbeats.</b>"
        elif n_wait:
            summary = f"Waiting for heartbeats from {n_wait} device(s)…"
        else:
            summary = f"<span style='color:{GREEN}'>All {len(devs)} device(s) OK.</span>"
        if not armed:
            summary += " Monitoring is <b>disarmed</b>: no alerts will be sent."
        pending = ctl.emails.pending()
        if pending:
            summary += f" {pending} email(s) queued for retry."
        if ctl.bad_signatures:
            summary += f" {ctl.bad_signatures} packet(s) with bad signatures rejected."
        self.summary.setText(summary)

        if ctl.unpaired:
            names = ", ".join(f"“{n}” ({mac})" for mac, (n, _ip, _t) in ctl.unpaired.items())
            self.unpaired_label.setText(f"Unpaired monitor(s) on the network: {names}. Plug into this computer "
                                        "via USB and configure to pair.")
        else:
            self.unpaired_label.setText("")
        self.cfg_btn.setText("Configure device…" + (" ●" if self.detector.found else ""))

        icon = self.icons["off"] if not armed else self.icons["lost"] if n_lost else \
            self.icons["wait"] if n_wait or not devs else self.icons["ok"]
        if self.tray.icon().cacheKey() != icon.cacheKey():
            self.tray.setIcon(icon)
            self.setWindowIcon(icon)
        self.tray.setToolTip(f"{APP_DISPLAY_NAME} — " + ("disarmed" if not armed else
                             f"{n_lost} lost" if n_lost else "all OK" if devs else "no devices"))

    # -- actions
    def _toggle_armed(self):
        want = self.arm_btn.isChecked()
        if not want and QMessageBox.question(
                self, "Disarm?", "While disarmed, outages are not logged and no alerts are sent. Disarm?"
        ) != QMessageBox.StandardButton.Yes:
            self.arm_btn.setChecked(True)
            return
        self.ctl.set_armed(want)

    def _simulate(self):
        err = self.ctl.simulate_outage()
        if err:
            QMessageBox.information(self, "Simulate outage", err)
        else:
            self.statusBar().showMessage(f"Simulated outage running: 'restored' alert in {SIMULATED_OUTAGE_S} s.",
                                         SIMULATED_OUTAGE_S * 1000)

    def _selected_mac(self) -> str | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            if self.table.rowCount() == 1:
                return self.table.item(0, 0).data(Qt.ItemDataRole.UserRole)
            return None
        return self.table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)

    def _edit_device(self, *_):
        mac = self._selected_mac()
        if not mac:
            return
        dlg = EditDeviceDialog(self.ctl, mac, self)
        if dlg.exec():
            self.ctl.update_device(mac, dlg.name.text().strip() or self.ctl.cfg.devices[mac].name,
                                   dlg.threshold.value())

    def _forget_device(self):
        mac = self._selected_mac()
        if not mac:
            return
        name = self.ctl.cfg.devices[mac].name
        if QMessageBox.question(self, "Forget device", f"Stop monitoring “{name}” ({mac}) and delete its "
                                "pairing key? You can pair it again over USB.") == QMessageBox.StandardButton.Yes:
            self.ctl.forget_device(mac)

    def _flash(self, port: str, current_version: int | None) -> None:
        dlg = FlashDialog(self.detector, port, current_version, self)
        update = current_version is not None
        dlg.installed.connect(lambda p, h: QTimer.singleShot(0, lambda: self._device_plugged(p, h, quiet=update)))
        dlg.exec()

    def _unknown_board(self, port: str):
        self.bring_to_front()
        if QMessageBox.question(
                self, "ESP32 board connected",
                f"An ESP32 board was connected ({port}), but it isn't running the sump monitor software.\n\n"
                "If this is the XIAO ESP32-S3 for your sump pump, install the software on it now? "
                "Anything currently on the board will be erased.") == QMessageBox.StandardButton.Yes:
            self._flash(port, None)

    def _install_firmware_clicked(self):
        ports = serial_link.candidate_ports()
        if not ports:
            QMessageBox.information(self, "Install firmware",
                                    "No ESP32 board found on USB.\n\nPlug the XIAO ESP32-S3 into this computer "
                                    "with a USB data cable (some cables are charge-only), then try again.")
            return
        found = self.detector.found
        labels = [f"{p} — sump monitor v{found[p].get('ver')} ({found[p]['mac']})" if p in found
                  else f"{p} — other or no software" for p in ports]
        if len(ports) == 1:
            idx = 0
        else:
            choice, ok = QInputDialog.getItem(self, "Install firmware", "Which board?", labels, 0, False)
            if not ok:
                return
            idx = labels.index(choice)
        port = ports[idx]
        self._flash(port, found[port].get("ver") if port in found else None)

    def _needs_update(self, port: str, hello: dict) -> bool:
        """Offer a firmware update if the device is older than the bundled firmware. True = stop here."""
        bundle = firmware_bundle.load_bundle()
        ver = hello.get("ver", 0)
        if not bundle or ver >= bundle.version:
            return False
        self.bring_to_front()
        if QMessageBox.question(
                self, "Firmware update",
                f"The sump monitor on {port} has firmware version {ver}. This app includes version "
                f"{bundle.version}, which is needed to change its settings and for cloud backup alerts.\n\n"
                "Update it now? Its WiFi settings and pairing are kept.") == QMessageBox.StandardButton.Yes:
            self._flash(port, ver)
        return True

    def _device_plugged(self, port: str, hello: dict, quiet: bool = False):
        """quiet: just updated firmware; only prompt if something still needs doing."""
        if self._needs_update(port, hello):
            return
        mac = hello["mac"]
        paired = mac in self.ctl.cfg.devices
        configured = hello.get("configured")
        if paired and configured and self.ctl.cloud_enabled():
            d = self.ctl.cfg.devices[mac]
            if not d.cloud_ping_url or hello.get("ping_fp") != fingerprint(d.cloud_ping_url.encode()):
                self.bring_to_front()
                if QMessageBox.question(
                        self, "Finish cloud backup alerts",
                        f"“{d.name}” is connected by USB. Turn on cloud backup alerts for it now? "
                        "This takes a few seconds.") == QMessageBox.StandardButton.Yes:
                    self._enable_cloud_on(port, mac)
                return
        if quiet and paired and configured and mac not in self.ctl.needs_repair:
            return
        if paired and configured:
            text = (f"Sump monitor device {mac} (“{self.ctl.cfg.devices[mac].name}”) is connected by USB."
                    "\n\nIt is already configured and paired. Change its settings?")
        else:
            text = (f"A sump monitor device ({mac}) was connected by USB.\n\n"
                    + ("It needs WiFi settings." if not configured else "It is not paired with this computer yet.")
                    + " Configure it now?")
        self.bring_to_front()
        if QMessageBox.question(self, "Device connected", text) == QMessageBox.StandardButton.Yes:
            self._open_configure(port, hello)

    def _enable_cloud_on(self, port: str, mac: str):
        d = self.ctl.cfg.devices[mac]
        self.detector.busy.add(port)
        self.statusBar().showMessage(f"Setting up cloud backup alerts on “{d.name}”…")

        def work():
            res = self.ctl.cloud_prepare(mac, d.name, d.threshold_s)
            if res.get("error"):
                raise RuntimeError(res["error"])
            link, _ = serial_link.open_device(port)
            try:
                serial_link.set_ping_url(link, res["ping_url"])
            finally:
                link.close()
            return res

        def done(res):
            self.detector.busy.discard(port)
            self.ctl.cloud_mark_on_device(mac, res)
            self.statusBar().showMessage("")
            QMessageBox.information(self, "Cloud backup alerts",
                                    f"✅ Cloud backup alerts are on for “{d.name}”. You can unplug it "
                                    "and put it back on the sump pump controller.")

        def fail(msg):
            self.detector.busy.discard(port)
            self.statusBar().showMessage("")
            QMessageBox.warning(self, "Cloud backup alerts", f"Could not finish the setup: {msg}\n\n"
                                "Unplug the device, plug it back in, and try again.")
        run_async(work, done, fail)

    def _configure_clicked(self):
        found = self.detector.found
        if not found:
            ports = serial_link.candidate_ports()
            QMessageBox.information(
                self, "Configure device",
                "No sump monitor device found on USB.\n\nPlug the XIAO ESP32-S3 into this computer with a USB "
                "data cable (some cables are charge-only). If it was just flashed, unplug and replug it."
                + (f"\n\nESP32 ports seen but not responding: {', '.join(ports)}" if ports else ""))
            self.detector.scan()
            return
        if len(found) == 1:
            port = next(iter(found))
        else:
            labels = [f"{p} — {h['mac']}" for p, h in found.items()]
            choice, ok = QInputDialog.getItem(self, "Configure device", "Which device?", labels, 0, False)
            if not ok:
                return
            port = list(found)[labels.index(choice)]
        self._open_configure(port, found[port])

    def _open_configure(self, port: str, hello: dict):
        if self._needs_update(port, hello):
            return
        ConfigureDeviceDialog(self.ctl, self.detector, port, hello, self).exec()

    def _popup(self, title: str, text: str, is_lost: bool):
        box = QMessageBox(QMessageBox.Icon.Critical if is_lost else QMessageBox.Icon.Information, title,
                          f"{text}\n\n{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                          QMessageBox.StandardButton.Ok, self)
        box.setWindowModality(Qt.WindowModality.NonModal)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.finished.connect(lambda _=None, b=box: self._popups.remove(b) if b in self._popups else None)
        self._popups.append(box)
        self.bring_to_front()
        box.show()
        box.raise_()
        box.activateWindow()

    # -- window / tray
    def bring_to_front(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        if self.quitting or not self.tray.isVisible():
            if not self.quitting and QMessageBox.question(
                    self, "Quit?", "Quitting stops monitoring. Quit anyway?") != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            event.accept()
            return
        event.ignore()
        self.hide()
        if not self._told_tray:
            self._told_tray = True
            where = "menu bar" if sys.platform == "darwin" else "system tray (near the clock)"
            self.tray.showMessage(APP_DISPLAY_NAME, f"Still monitoring in the background. Use the {where} icon "
                                  "to reopen or quit.", QSystemTrayIcon.MessageIcon.Information, 8000)

    def quit(self):
        if QMessageBox.question(self, "Quit?", "Quitting stops monitoring the sump pump. Quit anyway?") \
                != QMessageBox.StandardButton.Yes:
            return
        self.quitting = True
        self.close()
        from PySide6.QtWidgets import QApplication
        QApplication.quit()


class _LogBridge(QObject):
    line = Signal(str)
