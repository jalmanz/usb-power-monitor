"""Qt widgets: main window, dialogs, USB device detection."""
from __future__ import annotations

import secrets
import sys
import threading
from datetime import datetime

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QFont, QIcon, QPainter, QPainterPath, QPixmap, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QRadioButton, QSpinBox,
    QSplitter,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from . import APP_DISPLAY_NAME, config, firmware_bundle, serial_link
from . import cloud as cloud_mod
from .protocol import fingerprint
from .controller import Controller
from .messages import fmt_duration, fmt_uptime
from .monitor import OK

GREEN, RED, GREY, AMBER = "#2e9d4f", "#d23c3c", "#8a8f98", "#d08a12"
# Solid button fills with white text: readable in light and dark mode (contrast >= 4.5:1).
ARMED_BG, DISARMED_BG, PARTLY_BG = "#1e7e34", "#5f6368", "#b45309"


def solid_style(bg: str, radius: int = 8, pad: str = "6px 14px") -> str:
    return (f"QPushButton {{ background-color: {bg}; color: white; border: none; border-radius: {radius}px; "
            f"padding: {pad}; font-weight: 600; }} "
            f"QPushButton:pressed {{ background-color: #202124; }} "
            f"QPushButton:disabled {{ background-color: #9aa0a6; color: #f1f3f4; }}")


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
    """Polls for ESP32-S3 serial ports and probes new ones for the power monitor firmware."""
    detected = Signal(str, dict)          # port, hello response
    unknown = Signal(str)                 # ESP32 port that isn't running power monitor firmware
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

class FlashDialog(QDialog):
    """Installs the firmware bundled with the app onto a XIAO over USB (esptool in a child process).

    A board already running this firmware reports its chip; any other board is identified first
    (esptool chip-id), then the matching firmware is installed."""
    installed = Signal(str, dict)          # port, hello from the freshly flashed device

    def __init__(self, detector: DeviceDetector, port: str, current_version: int | None,
                 chip: str | None = None, parent=None):
        super().__init__(parent)
        self.detector, self.port = detector, port
        self.fresh = current_version is None   # not running our firmware → identify it, wipe it first
        self.chip = None if self.fresh else (chip or "esp32s3")    # firmware v2 and older: S3 only
        self.bundle = firmware_bundle.load_bundle(self.chip) if self.chip else None
        self.proc: QProcess | None = None
        self.phase = "flash"
        self.parser: firmware_bundle.ProgressParser | None = None
        self._output: list[str] = []
        self.setWindowTitle("Install firmware")
        self.setMinimumWidth(520)

        boards = " or ".join(firmware_bundle.supported().values()) or "a supported XIAO board"
        if self.fresh:
            what = ("This installs the Wattchdog software on the board connected to "
                    f"<b>{port}</b>.<br><br><b>Anything currently on that board will be erased.</b> "
                    f"Only continue if this is the {boards} you want to use as a Wattchdog monitor.")
        else:
            new = firmware_bundle.bundled_version() or "?"
            change = (f"reinstalls firmware version {new} on" if current_version == new else
                      f"updates firmware version {current_version} to version {new} on")
            what = (f"This {change} the power monitor on <b>{port}</b>.<br>"
                    "Its WiFi settings are kept.")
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
        if not firmware_bundle.supported() or (self.chip and self.bundle is None):
            self.start_btn.setEnabled(False)
            self.status.setText("❌ This copy of the app doesn't include firmware for this board.")

        lay = QVBoxLayout(self)
        lay.addWidget(intro)
        lay.addWidget(self.bar)
        lay.addWidget(self.status)
        lay.addWidget(show)
        lay.addWidget(self.details)
        lay.addWidget(self.buttons)

    def _start(self):
        self.detector.busy.add(self.port)
        self.start_btn.setEnabled(False)
        self.close_btn.setEnabled(False)
        self._output.clear()
        self.details.clear()
        self.bar.setValue(0)
        if self.bundle is None:
            self.phase = "detect"
            self.status.setText("Identifying the board…")
            self._run(firmware_bundle.detect_args(self.port))
        else:
            self._start_flash()

    def _start_flash(self):
        self.phase = "flash"
        self.parser = firmware_bundle.ProgressParser(self.bundle)
        self.status.setText(self.parser.status)
        self._run(firmware_bundle.esptool_args(self.bundle, self.port, erase_all=self.fresh))

    def _run(self, esptool_args: list[str]):
        cmd = firmware_bundle.self_command() + ["--esptool"] + esptool_args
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
        if self.proc is None:
            return
        data = bytes(self.proc.readAllStandardOutput()).decode(errors="replace")
        for line in data.replace("\r", "\n").splitlines():
            if not line.strip():
                continue
            self._output.append(line)
            if not line.lstrip().startswith("Writing at"):     # keep the details pane readable
                self.details.appendPlainText(line)
            if self.phase == "flash" and self.parser:
                self.parser.feed(line)
        if self.phase == "flash" and self.parser:
            self.bar.setValue(int(self.parser.percent))
            self.status.setText(self.parser.status)

    def _fail(self, message: str, retry: bool = True):
        self.detector.busy.discard(self.port)
        self.status.setText("❌ " + message)
        self.start_btn.setText("Try again")
        self.start_btn.setEnabled(retry)
        self.close_btn.setEnabled(True)

    def _finished(self, code, _status=None):
        if self.proc is None:
            return
        self.proc = None
        if self.phase == "detect":
            chip = firmware_bundle.parse_chip("\n".join(self._output))
            if code != 0 or chip is None:
                return self._fail(self._explain_failure())
            supported = firmware_bundle.supported()
            if chip not in supported:
                pretty = chip.upper().replace("ESP32", "ESP32-").rstrip("-")
                return self._fail(f"This board is an {pretty}. Wattchdog works with: "
                                  f"{', '.join(supported.values())}.", retry=False)
            self.chip, self.bundle = chip, firmware_bundle.load_bundle(chip)
            self.details.appendPlainText(f"--- {self.bundle.name}: installing firmware ---")
            self._output.clear()
            return self._start_flash()
        if code != 0:
            return self._fail(self._explain_failure())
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
        if "wrong chip" in out or ("this chip is" in out and "not" in out):
            return ("The board doesn't match the firmware. Unplug it, plug it back in, and click "
                    "Install firmware… again so the app can identify it.")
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
                self.status.setText(f"✅ Wattchdog firmware version {want} is installed and running.")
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
    """Step-by-step alert setup (healthchecks.io or a custom server), written for non-technical users."""

    def __init__(self, ctl: Controller, parent=None):
        super().__init__(parent)
        self.ctl = ctl
        self.setWindowTitle("Alerts")
        self.setMinimumWidth(620)
        lay = QVBoxLayout(self)

        intro = QLabel(
            "<h3>Set up alerts</h3>"
            "Your Wattchdog device checks in with an alert service every minute. If the check-ins stop "
            "— because the equipment it's plugged into lost power, the <b>whole house</b> lost power, or the "
            "home internet is down — the service emails you, and emails again when they resume. This "
            "computer does not need to stay on.")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        self.connected_box = QWidget()
        cl = QVBoxLayout(self.connected_box)
        cl.setContentsMargins(0, 8, 0, 0)
        self.connected_label = QLabel()
        self.connected_label.setWordWrap(True)
        self.connected_label.setOpenExternalLinks(True)
        disconnect = QPushButton("Turn off alerts…")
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
        sl.addWidget(QLabel("<b>Which alert service do you want to use?</b>"))
        self.hosted_radio = QRadioButton("healthchecks.io — free, nothing to install (recommended)")
        self.custom_radio = QRadioButton("A custom server — your own, or one someone runs for you")
        group = QButtonGroup(self)
        group.addButton(self.hosted_radio)
        group.addButton(self.custom_radio)
        sl.addWidget(self.hosted_radio)
        sl.addWidget(self.custom_radio)

        # healthchecks.io steps
        self.hosted_box = QWidget()
        hl = QVBoxLayout(self.hosted_box)
        hl.setContentsMargins(0, 6, 0, 0)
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
        hl.addWidget(step1)
        hl.addWidget(b1, alignment=Qt.AlignmentFlag.AlignLeft)
        hl.addWidget(step2)
        sl.addWidget(self.hosted_box)

        # custom server steps
        self.custom_box = QWidget()
        xl = QVBoxLayout(self.custom_box)
        xl.setContentsMargins(0, 6, 0, 0)
        c1 = QLabel("<b>Step 1.</b> Enter the server's address. If someone else runs the server, they will "
                    "give it to you.")
        c1.setWordWrap(True)
        self.server_edit = QLineEdit(ctl.cfg.cloud_server)
        self.server_edit.setPlaceholderText("https://alerts.example.com")
        open_server = QPushButton("Open the server's website")
        open_server.clicked.connect(self._open_server)
        srow = QHBoxLayout()
        srow.addWidget(self.server_edit, 1)
        srow.addWidget(open_server)
        c2 = QLabel("<b>Step 2.</b> Log in on the server's website (ask whoever runs it for an account if "
                    "you don't have one). Open your project and click <b>Settings</b> at the top. Under "
                    "<b>API Access</b>, click <b>Create API key</b>. Use the regular key, <i>not</i> the "
                    "read-only one, and copy it.")
        c2.setWordWrap(True)
        xl.addWidget(c1)
        xl.addLayout(srow)
        xl.addWidget(c2)
        sl.addWidget(self.custom_box)

        step3 = QLabel("<b>Step 3.</b> Paste the API key here and click Connect:")
        self.key_edit = QLineEdit()
        self.key_edit.setPlaceholderText("Paste API key")
        self.connect_btn = QPushButton("Connect")
        self.connect_btn.clicked.connect(self._connect)
        krow = QHBoxLayout()
        krow.addWidget(self.key_edit, 1)
        krow.addWidget(self.connect_btn)
        sl.addWidget(step3)
        sl.addLayout(krow)
        lay.addWidget(self.setup_box)

        (self.custom_radio if ctl.cfg.cloud_server else self.hosted_radio).setChecked(True)
        self.hosted_radio.toggled.connect(self._choice_changed)
        self._choice_changed()

        self.status = QLabel()
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        lay.addWidget(close)
        ctl.devices_changed.connect(self._refresh)
        self._refresh()

    def _choice_changed(self, *_):
        custom = self.custom_radio.isChecked()
        self.hosted_box.setVisible(not custom)
        self.custom_box.setVisible(custom)
        self.adjustSize()

    def _server(self) -> str:
        """The chosen service: "" for healthchecks.io, else the cleaned-up custom address (ValueError if bad)."""
        if not self.custom_radio.isChecked():
            return ""
        if not self.server_edit.text().strip():
            raise ValueError("enter the server's address in step 1")
        return cloud_mod.normalize_server(self.server_edit.text())

    def _open_server(self):
        try:
            server = self._server()
        except ValueError as e:
            self.status.setText(f"⚠ Server address: {e}.")
            return
        self.status.setText("")
        QDesktopServices.openUrl(QUrl(cloud_mod.site_root(server)))

    def _refresh(self):
        on = self.ctl.cloud_enabled()
        self.connected_box.setVisible(on)
        self.setup_box.setVisible(not on)
        if not on:
            return
        label, url = self.ctl.service_name(), self.ctl.service_url()
        devs = list(self.ctl.cfg.devices.values())
        lines = []
        for d in devs:
            lines.append(f"• <b>{d.name}</b>: {cloud_text(self.ctl, d)}")
        need_usb = [d for d in devs if not d.cloud_on_device]
        text = (f"✅ <b>Connected to {label}.</b> Alerts go to the email address of your {label} account. "
                "To alert more people, or to get phone notifications, add them under <b>Integrations</b> "
                f"at <a href='{url}/'>{label}</a>.<br><br>")
        text += "<br>".join(lines) if lines else "No devices paired yet."
        if need_usb:
            text += ("<br><br><b>Last step:</b> plug each device marked “plug in” into this computer "
                     "by USB once. The app will offer to finish the setup.")
        self.connected_label.setText(text)

    def _connect(self):
        try:
            server = self._server()
        except ValueError as e:
            self.status.setText(f"⚠ Server address: {e}.")
            return
        label = cloud_mod.service_label(server)
        key = self.key_edit.text().strip()
        if len(key) < 16:
            self.status.setText(f"⚠ That doesn't look like an API key. Copy the whole key from {label}.")
            return
        self.connect_btn.setEnabled(False)
        self.status.setText(f"Checking {label} and the key…")

        def ok(channels):
            self.connect_btn.setEnabled(True)
            self.ctl.cloud_connect(key, server)
            if channels:
                where = ", ".join(f"{c.get('kind', '')}: {c.get('name', '')}".strip(": ") for c in channels)
                self.status.setText(f"✅ Connected. Alerts will be sent via: {where}")
            else:
                self.status.setText(
                    f"⚠ Connected, but your {label} project has no way to alert you yet. On "
                    f"{label} open <b>Integrations</b>, add <b>Email</b> with your address, then click "
                    "Close here and reopen this window.")
            self._refresh()

        def fail(msg):
            self.connect_btn.setEnabled(True)
            self.status.setText(f"❌ Could not connect: {msg}")
        run_async(lambda: Controller.cloud_test_key(key, server), ok, fail)

    def _disconnect(self):
        label = self.ctl.service_name()
        if QMessageBox.question(
                self, "Turn off alerts",
                f"Turn off alerts? This deletes the checks this app created on {label}, and no "
                "alerts will be sent for any device. To switch to a different alert service, turn alerts "
                "off here, then connect the other service.") \
                == QMessageBox.StandardButton.Yes:
            self.ctl.cloud_disconnect()
            self.status.setText("Alerts are off.")
            self._refresh()


def cloud_text(ctl: Controller, d) -> str:
    """One-line alert-service status for a device."""
    if not ctl.cloud_enabled():
        return "Alerts not set up"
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


def _alert_delay_box(value_s: int) -> QSpinBox:
    box = QSpinBox()
    box.setRange(2, 60)
    box.setSuffix(" min")
    box.setValue(max(2, min(60, round(value_s / 60))))
    box.setToolTip("How long after the device's last check-in the alert service alerts you. The device "
                   "checks in every minute; 2 minutes is the shortest allowed.")
    return box


class EditDeviceDialog(QDialog):
    def __init__(self, ctl: Controller, mac: str, parent=None):
        super().__init__(parent)
        d = ctl.cfg.devices[mac]
        self.setWindowTitle(f"Device {mac}")
        form = QFormLayout(self)
        self.name = QLineEdit(d.name)
        self.name.setMaxLength(32)
        self.alert_after = _alert_delay_box(d.threshold_s)
        form.addRow("Name:", self.name)
        form.addRow("Alert after no check-in for:", self.alert_after)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)


class ConfigureDeviceDialog(QDialog):
    """Writes WiFi / name / check-in address over USB serial, verifies by read-back, then adds the device."""

    def __init__(self, ctl: Controller, detector: DeviceDetector, port: str, hello: dict, parent=None):
        super().__init__(parent)
        self.ctl, self.detector, self.port, self.mac = ctl, detector, port, hello["mac"]
        self.link: serial_link.DeviceLink | None = None
        self._cancelled = False
        self._pass_set = False
        self._old_ssid = ""
        self.setWindowTitle("Set up power monitor device")
        self.setMinimumWidth(500)
        detector.busy.add(port)

        known = self.mac in ctl.cfg.devices
        intro = QLabel(f"<b>Device {self.mac}</b> on {port}<br>"
                       + ("Already added to this app — saving updates its settings." if known
                          else "Enter the WiFi network it should use in the basement."))
        intro.setWordWrap(True)
        if not ctl.cloud_enabled():
            intro.setText(intro.text() + "<br><br><b>Note:</b> alerts aren't set up yet. You can do that "
                          "afterwards with <b>Alerts…</b>; you'll then plug the device in once more.")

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
        self.name = QLineEdit(ctl.cfg.devices[self.mac].name if known else "Basement sump pump")
        self.name.setMaxLength(32)
        self.alert_after = _alert_delay_box(ctl.cfg.devices[self.mac].threshold_s if known
                                            else config.DEFAULT_THRESHOLD_S)
        # Boards with an antenna switch (XIAO ESP32-C6): built-in ceramic or external U.FL antenna.
        self.has_antenna_switch = bool(hello.get("ant_ctl"))
        self.antenna = QComboBox()
        self.antenna.addItems(["Built-in antenna", "External antenna (U.FL connector)"])
        self.antenna.setToolTip("Choose External only if an antenna is screwed or clipped onto the board's "
                                "small round U.FL connector. With no antenna attached, External gives almost "
                                "no WiFi range.")
        form.addRow("WiFi network (SSID):", self.ssid)
        form.addRow("WiFi password:", pw_row)
        form.addRow("Device name:", self.name)
        form.addRow("Alert after no check-in for:", self.alert_after)
        if self.has_antenna_switch:
            form.addRow("Antenna:", self.antenna)

        self.status = QLabel("Reading current settings from the device…")
        self.status.setWordWrap(True)
        self.buttons = QDialogButtonBox()
        self.save_btn = self.buttons.addButton("Save to device", QDialogButtonBox.ButtonRole.AcceptRole)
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

    def _open_and_read(self):
        self.link, _ = serial_link.open_device(self.port)
        return self.link.get()

    def _prefill(self, info: dict):
        if info.get("ssid"):
            self.ssid.setText(info["ssid"])
        if info.get("pass_set"):
            self.password.setPlaceholderText("Leave blank to keep the current password")
        if self.mac not in self.ctl.cfg.devices and info.get("name") and info["name"] != "Sump pump controller":
            self.name.setText(info["name"])
        self._pass_set = bool(info.get("pass_set"))
        self._old_ssid = info.get("ssid", "")
        self._interval = int(info.get("int") or config.DEFAULT_INTERVAL_S)
        if self.has_antenna_switch:
            self.antenna.setCurrentIndex(1 if info.get("ant") == 1 else 0)
        self.status.setText(f"Device WiFi status: {info.get('wifi')}." + (
            f" IP {info['ip']}, signal {rssi_text(info.get('rssi'))}." if info.get("ip") else ""))
        self.save_btn.setEnabled(True)

    def _open_failed(self, msg: str):
        self.status.setText(f"❌ Could not talk to the device: {msg}\nUnplug it, plug it back in, and try again.")

    def _write(self):
        ssid, name = self.ssid.text().strip(), self.name.text().strip()
        pw = self.password.text()
        alert_after = self.alert_after.value() * 60
        interval = getattr(self, "_interval", config.DEFAULT_INTERVAL_S)
        antenna = self.antenna.currentIndex() if self.has_antenna_switch else None
        err = None
        if not ssid:
            err = "Enter the WiFi network name."
        elif not name or not name.isascii() or not name.isprintable():
            err = "Device name must be plain letters, numbers and punctuation."
        elif pw and not 8 <= len(pw) <= 63:
            err = "WiFi passwords are 8–63 characters."
        if err:
            self.status.setText(f"⚠ {err}")
            return
        if not pw and (not self._pass_set or ssid != self._old_ssid):
            if QMessageBox.question(self, "No password", f"Is “{ssid}” an open network with no "
                                    "password?") != QMessageBox.StandardButton.Yes:
                return
        password: str | None = pw if (pw or not self._pass_set or ssid != self._old_ssid) else None
        key = secrets.token_bytes(32)      # signs its heartbeats; not stored on this computer
        self.save_btn.setEnabled(False)
        self.status.setText("Saving settings and verifying…")

        def work():
            assert self.link
            cloud_res = self.ctl.cloud_prepare(self.mac, name, alert_after)
            if cloud_res.get("error"):
                raise RuntimeError(f"{self.ctl.service_name()}: {cloud_res['error']}. Check your internet "
                                   "connection.")
            serial_link.configure(self.link, ssid=ssid, password=password, name=name,
                                  interval_s=interval, threshold_s=min(alert_after, 3600), key=key,
                                  ping_url=cloud_res.get("ping_url", ""), antenna=antenna)
            return cloud_res

        def written(cloud_res):
            self.ctl.pair_device(self.mac, name, interval, alert_after, cloud_res)
            self.status.setText("✅ Settings saved and verified.\nWaiting for the device to join WiFi…")
            run_async(lambda: serial_link.wait_for_wifi(self.link, 30, lambda: self._cancelled),
                      self._wifi_result, lambda m: self.status.setText(f"Saved. ({m})"))

        def failed(msg):
            self.save_btn.setEnabled(True)
            self.status.setText(f"❌ Not saved: {msg}")
        run_async(work, written, failed)

    def _wifi_result(self, info: dict):
        if info.get("wifi") == "connected":
            alerts = ("\n✅ Alerts are set up for this device." if self.ctl.cloud_enabled() else
                      "\n⚠ Alerts aren't set up yet: click Alerts… in the main window next.")
            self.status.setText(
                f"✅ Settings saved and verified.\n✅ Connected to WiFi: IP {info.get('ip')}, "
                f"signal {rssi_text(info.get('rssi'))}.{alerts}\n\nYou can now unplug the device and plug it "
                "into the USB port of the equipment to monitor.")
        else:
            self.status.setText(
                "✅ Settings saved and verified.\n⚠ The device has not joined WiFi yet. Check the network "
                "name and password. The ESP32 only supports 2.4 GHz WiFi (not 5 GHz-only networks).")
        self.save_btn.setEnabled(True)
        self.save_btn.setText("Save again")

    def done(self, r):
        self._cancelled = True
        link, self.link = self.link, None
        if link:
            link.close()
        self.detector.busy.discard(self.port)
        super().done(r)


# ---------------------------------------------------------------- main window

class MainWindow(QMainWindow):
    COLS = ["Device", "Armed", "Alerts", "Seen on this network", "WiFi signal", "Device uptime",
            "MAC"]

    def __init__(self, ctl: Controller):
        super().__init__()
        self.ctl = ctl
        self.setWindowTitle(APP_DISPLAY_NAME)
        self.resize(980, 620)
        self.icons = {k: make_icon(c) for k, c in (("ok", GREEN), ("lost", RED), ("off", GREY), ("wait", AMBER))}
        self.setWindowIcon(self.icons["ok"])

        # -- top bar
        self.arm_btn = QPushButton()
        self.arm_btn.setMinimumHeight(48)
        self.arm_btn.setMinimumWidth(190)
        f = QFont()
        f.setPointSize(f.pointSize() + 1)
        f.setBold(True)
        self.arm_btn.setFont(f)
        self.arm_btn.setToolTip("Arms or disarms every device at once. Disarming pauses the alert "
                                "service's checks, so no alerts are sent (for example during maintenance). Use each "
                                "device's own button to arm or disarm just that device.")
        self.arm_btn.clicked.connect(self._arm_all_clicked)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setOpenExternalLinks(True)
        self.test_btn = QPushButton("Send test alert")
        self.test_btn.setToolTip("Makes the alert service send a real DOWN alert for the selected device now; an "
                                 "UP alert follows within a minute when the device checks in again.")
        self.test_btn.clicked.connect(self._test_alert)
        fw_btn = QPushButton("Install firmware…")
        fw_btn.setToolTip("Install or update the Wattchdog software on a XIAO connected by USB")
        fw_btn.clicked.connect(self._install_firmware_clicked)
        self.cfg_btn = QPushButton("Set up device…")
        self.cfg_btn.clicked.connect(self._configure_clicked)
        self.alerts_btn = QPushButton("Alerts…")
        self.alerts_btn.clicked.connect(lambda: CloudSetupDialog(ctl, self).exec())
        top = QHBoxLayout()
        top.addWidget(self.arm_btn)
        top.addWidget(self.summary, 1)
        for w in (self.test_btn, fw_btn, self.cfg_btn, self.alerts_btn):
            top.addWidget(w)

        # -- device table
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)   # holds the Armed / Disarmed buttons
        hdr.resizeSection(1, 132)
        self.table.doubleClicked.connect(self._edit_device)
        edit_btn = QPushButton("Edit…")
        edit_btn.clicked.connect(self._edit_device)
        forget_btn = QPushButton("Remove device")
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
        log_hdr.addWidget(QLabel("<b>Activity log</b> (while this app is open)"), 1)
        log_hdr.addWidget(open_folder)
        ll.addLayout(log_hdr)
        ll.addWidget(self.log_view)

        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(dev_box)
        split.addWidget(log_box)
        split.setSizes([300, 300])
        central = QWidget()
        cl = QVBoxLayout(central)
        cl.addLayout(top)
        cl.addWidget(split, 1)
        self.setCentralWidget(central)

        # -- USB detection
        self.detector = DeviceDetector(self)
        self.detector.detected.connect(self._device_plugged)
        self.detector.unknown.connect(self._unknown_board)

        # -- controller signals
        self._log_bridge = _LogBridge()
        self._log_bridge.line.connect(self.log_view.appendPlainText)
        ctl.log.add_listener(self._log_bridge.line.emit)
        ctl.devices_changed.connect(self.refresh)
        ctl.cloud_changed.connect(self.refresh)
        ctl.status.connect(lambda m: self.statusBar().showMessage(m, 0))
        self.refresh()

    # -- refresh
    def refresh(self):
        ctl = self.ctl
        n_armed, n_all = ctl.armed_counts()
        self.arm_btn.setEnabled(n_all > 0)
        if n_all and n_armed == n_all:
            text, bg = "● ALL ARMED\nclick to disarm all", ARMED_BG
        elif n_all and n_armed == 0:
            text, bg = "○ ALL DISARMED\nclick to arm all", DISARMED_BG
        elif n_all:
            text, bg = f"◐ {n_all - n_armed} OF {n_all} DISARMED\nclick to arm all", PARTLY_BG
        else:
            text, bg = "ARM ALL\nno devices yet", DISARMED_BG
        self.arm_btn.setText(text)
        self.arm_btn.setStyleSheet(solid_style(bg))

        devs = sorted(ctl.cfg.devices.values(), key=lambda d: d.name.lower())
        self.table.setRowCount(len(devs))
        n_down = n_pending = 0
        for row, d in enumerate(devs):
            ctext = cloud_text(ctl, d)
            if ctext.startswith("⚠"):
                n_down += 1
                ccolor = RED
            elif ctext.startswith("✔"):
                ccolor = GREEN
            elif not d.armed:
                ccolor = GREY
            else:
                n_pending += 1
                ccolor = AMBER
            self._row_arm_button(row, d)
            st = ctl.monitor.devices.get(d.mac)
            if st and st.last_seen_wall:
                local = ("✔ " if st.state == OK else "Not heard for ") + \
                    (ago(st.last_seen_wall) if st.state == OK
                     else fmt_duration((datetime.now() - st.last_seen_wall).total_seconds()))
                lcolor = GREEN if st.state == OK else AMBER
            else:
                local, lcolor = "Not seen since app opened", GREY
            low = st and st.rssi is not None and st.rssi < ctl.cfg.low_rssi_dbm
            cells = [d.name, "", ctext, local, rssi_text(st.rssi if st else None),
                     fmt_uptime(st.last_uptime_ms) if st and st.last_uptime_ms is not None else "—", d.mac]
            colors = [None, None, ccolor, lcolor, AMBER if low else None, None, None]
            for col, text in enumerate(cells):
                item = self.table.item(row, col)
                if item is None:
                    item = QTableWidgetItem()
                    self.table.setItem(row, col, item)
                item.setText(text)
                item.setData(Qt.ItemDataRole.UserRole, d.mac)
                item.setForeground(QBrush(QColor(colors[col])) if colors[col] else QBrush())
            self.table.item(row, 3).setToolTip("Live heartbeats received on this computer's network. For "
                                               "troubleshooting only; alerts come from "
                                               f"{ctl.service_name()}.")

        if not ctl.cloud_enabled():
            summary = (f"<b style='color:{RED}'>Alerts are not set up.</b> Click <b>Alerts…</b> to connect "
                       "a free healthchecks.io account or a custom server.")
        elif not devs:
            summary = "No devices yet. Plug a XIAO ESP32-S3 into this computer with a USB data cable."
        elif n_down:
            summary = f"<b style='color:{RED}'>{n_down} device(s) need attention.</b>"
        elif n_armed == 0:
            summary = "All devices are <b>disarmed</b> (paused): no alerts will be sent."
        elif n_pending:
            summary = f"Waiting for {n_pending} device(s) to check in…"
        elif n_armed < n_all:
            summary = (f"<span style='color:{GREEN}'>{n_armed} armed device(s) checking in.</span> "
                       f"<b>{n_all - n_armed} disarmed</b>: no alerts for {'it' if n_all - n_armed == 1 else 'them'}.")
        else:
            summary = f"<span style='color:{GREEN}'>All {len(devs)} device(s) checking in. Alerts are on.</span>"
        self.summary.setText(summary)
        self.alerts_btn.setText("Alerts…" if ctl.cloud_enabled() else "Set up alerts…")

        if ctl.unpaired:
            names = ", ".join(f"“{n}” ({mac})" for mac, (n, _ip, _t) in ctl.unpaired.items())
            self.unpaired_label.setText(f"Other power monitor(s) on this network: {names}. Plug one in by USB to "
                                        "add it here.")
        else:
            self.unpaired_label.setText("")
        self.cfg_btn.setText("Set up device…" + (" ●" if self.detector.found else ""))
        icon = self.icons["off"] if n_all and n_armed == 0 else self.icons["lost"] if n_down else \
            self.icons["wait"] if n_pending or not devs or not ctl.cloud_enabled() else self.icons["ok"]
        if self.windowIcon().cacheKey() != icon.cacheKey():
            self.setWindowIcon(icon)

    # -- actions
    def _row_arm_button(self, row: int, d) -> None:
        """The per-device Armed / Disarmed button in the Armed column."""
        btn = self.table.cellWidget(row, 1)
        if not isinstance(btn, QPushButton) or btn.property("mac") != d.mac:
            btn = QPushButton()
            btn.setProperty("mac", d.mac)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setMinimumWidth(116)
            btn.clicked.connect(lambda _=False, b=btn: self._device_arm_clicked(b.property("mac")))
            self.table.setCellWidget(row, 1, btn)
        text = "● Armed" if d.armed else "○ Disarmed"
        if btn.text() != text:
            btn.setText(text)
            btn.setStyleSheet(solid_style(ARMED_BG if d.armed else DISARMED_BG, radius=6, pad="3px 12px"))
            btn.setToolTip(f"Click to {'disarm' if d.armed else 'arm'} “{d.name}” only.")

    def _device_arm_clicked(self, mac: str):
        d = self.ctl.cfg.devices.get(mac)
        if not d:
            return
        if d.armed and QMessageBox.question(
                self, "Disarm device?", f"Disarm “{d.name}”? {self.ctl.service_name()} pauses its alerts until you arm it "
                "again. Other devices are not affected.") != QMessageBox.StandardButton.Yes:
            return
        self.ctl.set_device_armed(mac, not d.armed)

    def _arm_all_clicked(self):
        n_armed, n_all = self.ctl.armed_counts()
        if not n_all:
            return
        if n_armed == n_all:
            if QMessageBox.question(
                    self, "Disarm all?", f"Disarm all {n_all} device(s)? {self.ctl.service_name()} pauses their alerts until "
                    "you arm them again.") == QMessageBox.StandardButton.Yes:
                self.ctl.set_all_armed(False)
        else:
            self.ctl.set_all_armed(True)

    def _test_alert(self):
        mac = self._selected_mac()
        if not mac:
            QMessageBox.information(self, "Send test alert", "Select a device in the list first.")
            return
        err = self.ctl.send_test_alert(mac)
        if err:
            QMessageBox.information(self, "Send test alert", err)
        else:
            self.statusBar().showMessage("Sending test alert…")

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
                                   dlg.alert_after.value() * 60)

    def _forget_device(self):
        mac = self._selected_mac()
        if not mac:
            return
        name = self.ctl.cfg.devices[mac].name
        if QMessageBox.question(self, "Remove device", f"Remove “{name}” ({mac})? Its {self.ctl.service_name()} check is "
                                "deleted and no more alerts are sent for it. You can add it again over USB.") \
                == QMessageBox.StandardButton.Yes:
            self.ctl.forget_device(mac)

    def _flash(self, port: str, current_version: int | None, chip: str | None = None) -> None:
        dlg = FlashDialog(self.detector, port, current_version, chip, self)
        update = current_version is not None
        dlg.installed.connect(lambda p, h: QTimer.singleShot(0, lambda: self._device_plugged(p, h, quiet=update)))
        dlg.exec()

    def _unknown_board(self, port: str):
        self.bring_to_front()
        if QMessageBox.question(
                self, "ESP32 board connected",
                f"An ESP32 board was connected ({port}), but it isn't running the Wattchdog software.\n\n"
                "If this is the XIAO ESP32-S3 you want to use as a power monitor, install the software on it now? "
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
        labels = [f"{p} — Wattchdog v{found[p].get('ver')} ({found[p]['mac']})" if p in found
                  else f"{p} — other or no software" for p in ports]
        if len(ports) == 1:
            idx = 0
        else:
            choice, ok = QInputDialog.getItem(self, "Install firmware", "Which board?", labels, 0, False)
            if not ok:
                return
            idx = labels.index(choice)
        port = ports[idx]
        hello = found.get(port)
        self._flash(port, hello.get("ver") if hello else None, hello.get("chip") if hello else None)

    def _needs_update(self, port: str, hello: dict) -> bool:
        """Offer a firmware update if the device is older than the bundled firmware. True = stop here."""
        chip = hello.get("chip", "esp32s3")          # firmware v2 and older only existed for the S3
        bundle = firmware_bundle.load_bundle(chip)
        ver = hello.get("ver", 0)
        if not bundle or ver >= bundle.version:
            return False
        self.bring_to_front()
        if QMessageBox.question(
                self, "Firmware update",
                f"The power monitor on {port} has firmware version {ver}. This app includes version "
                f"{bundle.version}, which is needed for alerts and to change its settings.\n\n"
                "Update it now? Its WiFi settings are kept.") == QMessageBox.StandardButton.Yes:
            self._flash(port, ver, chip)
        return True

    def _device_plugged(self, port: str, hello: dict, quiet: bool = False):
        """quiet: just updated firmware; only prompt if something still needs doing."""
        if self._needs_update(port, hello):
            return
        mac = hello["mac"]
        known = mac in self.ctl.cfg.devices
        configured = hello.get("configured")
        if known and configured and self.ctl.cloud_enabled():
            d = self.ctl.cfg.devices[mac]
            if not d.cloud_ping_url or hello.get("ping_fp") != fingerprint(d.cloud_ping_url.encode()):
                self.bring_to_front()
                if QMessageBox.question(
                        self, "Finish alert setup",
                        f"“{d.name}” is connected by USB. Turn on alerts for it now? This takes a few seconds."
                ) == QMessageBox.StandardButton.Yes:
                    self._enable_cloud_on(port, mac)
                return
        if quiet and known and configured:
            return
        if known and configured:
            text = (f"Power monitor “{self.ctl.cfg.devices[mac].name}” ({mac}) is connected by USB.\n\n"
                    "Change its settings?")
        else:
            text = (f"A power monitor device ({mac}) was connected by USB.\n\n"
                    + ("It needs WiFi settings." if not configured else "It hasn't been added to this app yet.")
                    + " Set it up now?")
        self.bring_to_front()
        if QMessageBox.question(self, "Device connected", text) == QMessageBox.StandardButton.Yes:
            self._open_configure(port, hello)

    def _enable_cloud_on(self, port: str, mac: str):
        d = self.ctl.cfg.devices[mac]
        self.detector.busy.add(port)
        self.statusBar().showMessage(f"Setting up alerts on “{d.name}”…")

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
            QMessageBox.information(self, "Alerts", f"✅ Alerts are on for “{d.name}”. You can unplug it and "
                                    "plug it back into the equipment it monitors.")

        def fail(msg):
            self.detector.busy.discard(port)
            self.statusBar().showMessage("")
            QMessageBox.warning(self, "Alerts", f"Could not finish the setup: {msg}\n\n"
                                "Unplug the device, plug it back in, and try again.")
        run_async(work, done, fail)

    def _configure_clicked(self):
        found = self.detector.found
        if not found:
            ports = serial_link.candidate_ports()
            QMessageBox.information(
                self, "Set up device",
                "No power monitor device found on USB.\n\nPlug the XIAO ESP32-S3 into this computer with a USB "
                "data cable (some cables are charge-only). A new XIAO needs its software installed first: "
                "click Install firmware…"
                + (f"\n\nESP32 boards seen without Wattchdog software: {', '.join(ports)}" if ports else ""))
            self.detector.scan()
            return
        if len(found) == 1:
            port = next(iter(found))
        else:
            labels = [f"{p} — {h['mac']}" for p, h in found.items()]
            choice, ok = QInputDialog.getItem(self, "Set up device", "Which device?", labels, 0, False)
            if not ok:
                return
            port = list(found)[labels.index(choice)]
        self._open_configure(port, found[port])

    def _open_configure(self, port: str, hello: dict):
        if self._needs_update(port, hello):
            return
        ConfigureDeviceDialog(self.ctl, self.detector, port, hello, self).exec()

    def bring_to_front(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()


class _LogBridge(QObject):
    line = Signal(str)
