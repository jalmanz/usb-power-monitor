"""Build the firmware for every supported board and copy the flash images into the app.

Run after changing anything in firmware/:   python tools/update_firmware_bundle.py
Output: sump_monitor/firmware/<chip>/*.bin and sump_monitor/firmware/manifest.json (committed, so the
app can install firmware without PlatformIO). Images are written at their own offsets, not as a merged
factory image, so the NVS partition (0x9000-0xDFFF: WiFi settings, check-in URL, antenna, boot counter)
survives a firmware update.
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FW = ROOT / "firmware"
OUT = ROOT / "app" / "sump_monitor" / "firmware"
BOOT_APP0 = Path.home() / ".platformio/packages/framework-arduinoespressif32/tools/partitions/boot_app0.bin"
BOARDS = {   # chip id (matches SUMPMON_CHIP in firmware/src/config.h) -> PlatformIO env, display name
    "esp32s3": ("seeed_xiao_esp32s3", "Seeed XIAO ESP32-S3"),
    "esp32c6": ("seeed_xiao_esp32c6", "Seeed XIAO ESP32-C6"),
}

subprocess.check_call(["pio", "run"], cwd=FW)
version = int(re.search(r"#define SUMPMON_FW_VERSION\s+(\d+)", (FW / "src/config.h").read_text()).group(1))

if OUT.exists():
    shutil.rmtree(OUT)
manifest = {"version": version, "boards": {}}
for chip, (env, name) in BOARDS.items():
    build = FW / ".pio" / "build" / env
    (OUT / chip).mkdir(parents=True)
    files = [("0x0", build / "bootloader.bin"), ("0x8000", build / "partitions.bin"),
             ("0xe000", BOOT_APP0), ("0x10000", build / "firmware.bin")]
    for _, src in files:
        shutil.copy2(src, OUT / chip / src.name)
    manifest["boards"][chip] = {"name": name, "files": [[off, f"{chip}/{src.name}"] for off, src in files]}
(OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
print(f"Bundled firmware v{version} for {', '.join(BOARDS)} into {OUT}")
sys.exit(0)
