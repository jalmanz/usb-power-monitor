"""Firmware images shipped inside the app, and how to flash them with esptool.

The images (sump_monitor/firmware/) are produced by tools/update_firmware_bundle.py. They are written
at their own offsets rather than as one merged image, so the device's NVS partition (0x9000-0xDFFF:
WiFi settings, pairing key, cloud URL, boot counter) is preserved across firmware updates.

esptool runs in a child process: this app started again with "--esptool <args>" (see __main__.py).
That works both from source and inside the PyInstaller bundle, isolates esptool's global state, and
lets the UI stream its progress output.
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

BUNDLE_DIR = Path(__file__).resolve().parent / "firmware"
FLASH_BAUD = 921600          # ignored by the ESP32-S3's native USB, used by USB-UART bridges


@dataclass(frozen=True)
class Bundle:
    version: int
    chip: str                          # "esp32s3", "esp32c6" (esptool --chip name)
    name: str                          # board name for people, e.g. "Seeed XIAO ESP32-S3"
    files: list[tuple[str, Path]]      # (hex offset, image path)

    @property
    def total_bytes(self) -> int:
        return sum(p.stat().st_size for _, p in self.files)


def _manifest() -> dict | None:
    try:
        return json.loads((BUNDLE_DIR / "manifest.json").read_text())
    except (OSError, ValueError):
        return None


def supported() -> dict[str, str]:
    """chip -> board name, for every board this app can install firmware on."""
    m = _manifest() or {}
    return {chip: b.get("name", chip) for chip, b in (m.get("boards") or {}).items()}


def load_bundle(chip: str = "esp32s3") -> Bundle | None:
    m = _manifest()
    try:
        b = m["boards"][chip]
        files = [(off, BUNDLE_DIR / rel) for off, rel in b["files"]]
        if not all(p.is_file() for _, p in files):
            return None
        return Bundle(int(m["version"]), chip, b.get("name", chip), files)
    except (TypeError, KeyError, ValueError):
        return None


def bundled_version() -> int:
    m = _manifest()
    return int(m["version"]) if m else 0


def detect_args(port: str) -> list[str]:
    """esptool arguments that only identify the chip (used for boards not running our firmware)."""
    return ["--port", port, "--before", "usb-reset", "--after", "hard-reset", "chip-id"]


_CHIP_RE = re.compile(r"(?:Connected to|Chip type:|Chip is)\s+(ESP32(?:-[A-Z0-9]+)?)", re.I)


def parse_chip(output: str) -> str | None:
    """'Connected to ESP32-C6 on …' -> 'esp32c6'."""
    m = _CHIP_RE.search(output)
    return m.group(1).lower().replace("-", "") if m else None


def esptool_args(bundle: Bundle, port: str, erase_all: bool = False) -> list[str]:
    """erase_all: wipe the whole flash first (for boards running other software). Updates of our own
    firmware must not erase, so the device keeps its settings."""
    # usb-reset: the XIAO ESP32-S3 flashes over its built-in USB-Serial/JTAG, where the classic
    # DTR/RTS bootloader sequence is unreliable and the BOOT button may be inaccessible.
    args = ["--chip", bundle.chip, "--port", port, "--baud", str(FLASH_BAUD),
            "--before", "usb-reset", "--after", "hard-reset",
            "write-flash", "--flash-mode", "keep", "--flash-freq", "keep", "--flash-size", "keep"]
    if erase_all:
        args.append("--erase-all")
    for off, path in bundle.files:
        args += [off, str(path)]
    return args


def self_command() -> list[str]:
    """argv prefix that re-runs this app (frozen executable, or python -m sump_monitor)."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, "-m", "sump_monitor"]


_PCT = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")


class ProgressParser:
    """Turns esptool output into (overall percent, status text).

    esptool writes the images in order, printing "Writing at 0x… NN.N%" progress lines for the
    current image and "Wrote N bytes …" when it finishes; progress is weighted by image size.
    """

    def __init__(self, bundle: Bundle):
        sizes = [p.stat().st_size for _, p in bundle.files]
        self._weights = [s / sum(sizes) for s in sizes]
        self._done = 0                 # images finished
        self.percent = 0.0
        self.status = "Connecting to the device\u2026"

    def _set(self, current_fraction: float) -> None:
        i = min(self._done, len(self._weights) - 1)
        done = sum(self._weights[:self._done]) + (self._weights[i] * current_fraction
                                                   if self._done < len(self._weights) else 0)
        self.percent = max(self.percent, min(done, 1.0) * 100)

    def feed(self, line: str) -> None:
        text = line.strip()
        low = text.lower()
        n = len(self._weights)
        if low.startswith("connecting"):
            self.status = "Connecting to the device\u2026"
        elif low.startswith("writing at"):
            m = _PCT.search(text)
            if m:
                self._set(min(float(m.group(1)), 100.0) / 100)
            self.status = f"Writing firmware (part {min(self._done + 1, n)} of {n})\u2026"
        elif low.startswith("wrote "):
            self._done += 1
            self._set(0.0)
        elif low.startswith("hash of data verified"):
            self.status = "Verified" if self._done >= n else self.status
        elif "hard resetting" in low:
            self.percent = 100.0
            self.status = "Restarting the device\u2026"
