"""Build the firmware with PlatformIO and copy the flash images into the app (sump_monitor/firmware/).

Run after changing anything in firmware/:   python tools/update_firmware_bundle.py
The images are committed so the app can install firmware without PlatformIO on the user's computer.
Images are written at their own offsets (not a merged factory image) so the NVS partition
(0x9000-0xDFFF: WiFi settings, pairing key, boot counter) survives a firmware update.
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FW = ROOT / "firmware"
BUILD = FW / ".pio" / "build" / "seeed_xiao_esp32s3"
OUT = ROOT / "app" / "sump_monitor" / "firmware"
BOOT_APP0 = Path.home() / ".platformio/packages/framework-arduinoespressif32/tools/partitions/boot_app0.bin"

subprocess.check_call(["pio", "run"], cwd=FW)
version = int(re.search(r"#define SUMPMON_FW_VERSION\s+(\d+)", (FW / "src/config.h").read_text()).group(1))

OUT.mkdir(exist_ok=True)
for old in OUT.glob("*.bin"):
    old.unlink()
files = [("0x0", BUILD / "bootloader.bin"), ("0x8000", BUILD / "partitions.bin"),
         ("0xe000", BOOT_APP0), ("0x10000", BUILD / "firmware.bin")]
for _, src in files:
    shutil.copy2(src, OUT / src.name)
manifest = {"version": version, "chip": "esp32s3", "board": "Seeed XIAO ESP32-S3",
            "files": [[off, src.name] for off, src in files]}
(OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
print(f"Bundled firmware v{version} into {OUT}")
sys.exit(0)
