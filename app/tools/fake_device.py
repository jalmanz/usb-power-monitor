"""Pretend to be a XIAO: send signed heartbeats on the LAN, for testing the app without hardware.

    # 1. add a fake device to the app (do this while the app is NOT running). It shows up in the
    #    "Seen on this network" column; it has no healthchecks.io check, so it never alerts.
    python tools/fake_device.py --pair
    # 2. start the app, then run the fake device; Ctrl+C = "power loss"
    python tools/fake_device.py
    # or stop automatically after 60 s, or reboot (boot counter +1) on each start:
    python tools/fake_device.py --stop-after 60 --reboot

Use SUMPMON_PROFILE=test for both the app and this tool to keep test data separate.
"""
from __future__ import annotations

import argparse
import json
import secrets
import socket
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sump_monitor import config, protocol  # noqa: E402

STATE = config.data_dir() / "fake_device.json"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mac", default="02:00:00:5E:4D:01")
    ap.add_argument("--name", default="Fake sump controller")
    ap.add_argument("--interval", type=int, default=5)
    ap.add_argument("--threshold", type=int, default=30)
    ap.add_argument("--rssi", type=int, default=-62)
    ap.add_argument("--target", default="255.255.255.255")
    ap.add_argument("--pair", action="store_true", help="register this fake device with the app, then exit")
    ap.add_argument("--reboot", action="store_true", help="increment boot counter (simulates power cycle)")
    ap.add_argument("--stop-after", type=float, default=0)
    a = ap.parse_args()
    mac = protocol.normalize_mac(a.mac)

    if a.pair:
        key = secrets.token_bytes(32)
        cfg = config.load()
        cfg.devices[mac] = config.DeviceConfig(mac=mac, name=a.name, threshold_s=a.threshold,
                                               interval_s=a.interval,
                                               paired_at=datetime.now().isoformat(timespec="seconds"))
        config.save(cfg)
        STATE.write_text(json.dumps({"boot": 1, "key": key.hex()}))
        print(f"Paired {mac} in {config.config_path()}")
        return 0

    if not STATE.exists():
        print("Not added yet; run with --pair first (with the app closed).")
        return 1
    state = json.loads(STATE.read_text())
    key = bytes.fromhex(state["key"])
    if a.reboot:
        state["boot"] += 1
        STATE.write_text(json.dumps(state))
    boot = state["boot"]

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    t0 = time.monotonic()
    seq = 0
    print(f"Sending heartbeats as {mac} boot {boot} every {a.interval}s to {a.target}:{protocol.UDP_PORT}")
    try:
        while not a.stop_after or time.monotonic() - t0 < a.stop_after:
            hb = protocol.Heartbeat(mac=mac, name=a.name, uptime_ms=int((time.monotonic() - t0) * 1000),
                                    rssi=a.rssi, boot=boot, seq=seq, interval_s=a.interval,
                                    threshold_s=a.threshold)
            s.sendto(protocol.encode(hb, key), (a.target, protocol.UDP_PORT))
            print(f"  seq {seq}")
            seq += 1
            time.sleep(a.interval)
    except KeyboardInterrupt:
        pass
    print("Stopped (simulated power loss).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
