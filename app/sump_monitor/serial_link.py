"""USB serial link to the XIAO: discovery and the JSON-lines config protocol (firmware/src/console.cpp)."""
from __future__ import annotations

import json
import time

import serial
from serial.tools import list_ports

from .protocol import FW_NAME, fingerprint, normalize_mac

ESPRESSIF_VID = 0x303A


class DeviceError(RuntimeError):
    pass


def candidate_ports() -> list[str]:
    """Serial ports that look like an ESP32-S3 native USB port."""
    return sorted(p.device for p in list_ports.comports() if p.vid == ESPRESSIF_VID)


class DeviceLink:
    def __init__(self, port: str):
        self.port = port
        self._id = 0
        self._ser = serial.Serial()
        self._ser.port = port
        self._ser.baudrate = 115200
        self._ser.timeout = 0.2
        self._ser.write_timeout = 2
        # ESP32-S3 USB-Serial/JTAG resets the chip while RTS is asserted and DTR is not. macOS asserts
        # both on open and pyserial then applies DTR before RTS, so DTR=False/RTS=False passes through
        # the reset state and reboots the device on every open. DTR=True/RTS=False never does.
        self._ser.dtr = True
        self._ser.rts = False
        self._ser.open()
        time.sleep(0.2)
        self._ser.reset_input_buffer()

    def close(self) -> None:
        try:
            self._ser.close()
        except Exception:  # noqa: BLE001
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def command(self, cmd: str, timeout: float = 3.0, **fields) -> dict:
        self._id += 1
        req = {"cmd": cmd, "id": self._id, **fields}
        self._ser.write((json.dumps(req, separators=(",", ":")) + "\n").encode())
        self._ser.flush()
        deadline = time.monotonic() + timeout
        buf = b""
        while time.monotonic() < deadline:
            chunk = self._ser.readline()
            if not chunk:
                continue
            buf += chunk
            if not buf.endswith(b"\n"):
                continue
            line, buf = buf.strip(), b""
            if not line.startswith(b"{"):
                continue                    # "# ..." log lines
            try:
                resp = json.loads(line)
            except ValueError:
                continue
            if resp.get("id") != self._id:
                continue
            if not resp.get("ok"):
                raise DeviceError(resp.get("err", "device reported an error"))
            return resp
        raise DeviceError(f"no response to '{cmd}' from {self.port}")

    def hello(self) -> dict:
        resp = self.command("hello", timeout=1.5)
        if resp.get("fw") != FW_NAME:
            raise DeviceError("not a USB Power Monitor device")
        resp["mac"] = normalize_mac(resp["mac"])
        return resp

    def get(self) -> dict:
        resp = self.command("get")
        resp["mac"] = normalize_mac(resp["mac"])
        return resp


def open_device(port: str, attempts: int = 3) -> tuple[DeviceLink, dict]:
    """Open a port and confirm it runs this firmware. Returns (link, hello response)."""
    last: Exception | None = None
    link = DeviceLink(port)
    try:
        for _ in range(attempts):
            try:
                return link, link.hello()
            except DeviceError as e:
                last = e
    except Exception:
        link.close()
        raise
    link.close()
    raise DeviceError(str(last))


def configure(link: DeviceLink, *, ssid: str, password: str | None, name: str,
              interval_s: int, threshold_s: int, key: bytes, ping_url: str = "",
              antenna: int | None = None) -> dict:
    """Write settings, then read them back and verify. password=None keeps the device's current one.
    ping_url is the cloud check-in URL ("" turns cloud check-in off on the device).
    antenna: 0 = built-in, 1 = external (only for boards that report "ant_ctl"); None = leave as is."""
    fields = {"ssid": ssid, "name": name, "int": interval_s, "thr": threshold_s, "key": key.hex(),
              "ping": ping_url}
    if antenna is not None:
        fields["ant"] = antenna
    if password is not None:
        fields["pass"] = password
    link.command("set", timeout=5, **fields)

    info = link.get()
    mismatches = []
    if info.get("ssid") != ssid:
        mismatches.append("WiFi network")
    if info.get("name") != name:
        mismatches.append("device name")
    if info.get("int") != interval_s:
        mismatches.append("heartbeat interval")
    if info.get("thr") != threshold_s:
        mismatches.append("outage threshold")
    if info.get("key_fp") != fingerprint(key):
        mismatches.append("pairing key")
    if password is not None and info.get("pass_fp") != fingerprint(password.encode()):
        mismatches.append("WiFi password")
    if info.get("ping_fp") != fingerprint(ping_url.encode()):
        mismatches.append("cloud check-in address")
    if antenna is not None and info.get("ant") != antenna:
        mismatches.append("antenna")
    if mismatches:
        raise DeviceError("read-back did not match for: " + ", ".join(mismatches))
    return info


def wait_for_wifi(link: DeviceLink, timeout: float = 30.0, cancelled=lambda: False) -> dict:
    deadline = time.monotonic() + timeout
    info = link.get()
    while info.get("wifi") != "connected" and time.monotonic() < deadline and not cancelled():
        time.sleep(1)
        info = link.get()
    return info


def set_ping_url(link: DeviceLink, ping_url: str) -> dict:
    """Update only the cloud check-in URL, then verify it by read-back."""
    link.command("set", timeout=5, ping=ping_url)
    info = link.get()
    if info.get("ping_fp") != fingerprint(ping_url.encode()):
        raise DeviceError("read-back did not match for: cloud check-in address")
    return info
