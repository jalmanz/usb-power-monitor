from datetime import datetime, timedelta

import pytest

from sump_monitor import protocol, serial_link
from sump_monitor.monitor import LOST, OK, WAITING, Monitor

KEY = bytes(range(32))
MAC = "AA:BB:CC:DD:EE:FF"


def hb(seq=0, boot=1, rssi=-60, up=1000):
    return protocol.Heartbeat(MAC, "Basement", up, rssi, boot, seq, 10, 90)


# ------------------------------------------------------------------ protocol

def test_roundtrip():
    data = protocol.encode(hb(seq=5), KEY)
    got = protocol.decode(data, {MAC: KEY}.get)
    assert got == hb(seq=5)


def test_firmware_style_packet_verifies():
    # Exactly what ArduinoJson serializeJson emits (insertion order, no spaces).
    payload = (b'{"v":1,"mac":"AA:BB:CC:DD:EE:FF","name":"Sump \\"pit\\"","up":123,"rssi":-71,'
               b'"boot":3,"seq":0,"int":10,"thr":90}')
    data = payload + b"." + protocol.sign(payload, KEY).encode()
    got = protocol.decode(data, {MAC: KEY}.get)
    assert got.name == 'Sump "pit"' and got.boot == 3


def test_bad_signature_rejected():
    data = bytearray(protocol.encode(hb(), KEY))
    data[10] ^= 1
    with pytest.raises(protocol.PacketError):
        protocol.decode(bytes(data), {MAC: KEY}.get)
    with pytest.raises(protocol.BadSignature):
        protocol.decode(protocol.encode(hb(), b"x" * 32), {MAC: KEY}.get)


def test_unknown_device():
    with pytest.raises(protocol.UnknownDevice) as e:
        protocol.decode(protocol.encode(hb(), KEY), {}.get)
    assert e.value.mac == MAC


@pytest.mark.parametrize("junk", [b"", b"hello", b"{}." + b"0" * 64, b"x" * 2000])
def test_junk(junk):
    with pytest.raises(protocol.PacketError):
        protocol.decode(junk, {MAC: KEY}.get)


# ------------------------------------------------------------------ monitor

class Clock:
    def __init__(self):
        self.t = 1000.0
        self.base = datetime(2026, 1, 1, 12, 0, 0)

    def mono(self):
        return self.t

    def wall(self):
        return self.base + timedelta(seconds=self.t - 1000)


def make_monitor():
    c = Clock()
    m = Monitor(clock=c.mono, wall=c.wall)
    m.add_device(MAC, "Basement", 90)
    return m, c


def test_lost_and_restored():
    m, c = make_monitor()
    assert m.on_heartbeat(hb(0, up=5000))[0]
    assert m.devices[MAC].state == OK
    c.t += 89
    assert m.tick() == []
    c.t += 1
    [ev] = m.tick()
    assert ev.kind == "lost" and ev.last_uptime_ms == 5000
    assert m.tick() == []                       # only once
    c.t += 30
    ok, [ev] = m.on_heartbeat(hb(0, boot=2, up=2000))
    assert ok and ev.kind == "restored"
    assert ev.outage_s == pytest.approx(120)
    assert ev.rebooted is True and ev.uptime_ms == 2000


def test_waiting_device_times_out():
    m, c = make_monitor()
    assert m.devices[MAC].state == WAITING
    c.t += 90
    [ev] = m.tick()
    assert ev.kind == "lost" and ev.last_heartbeat is None
    assert m.devices[MAC].state == LOST


def test_stale_and_replayed_counters_rejected():
    m, _ = make_monitor()
    assert m.on_heartbeat(hb(5, boot=2))[0]
    assert not m.on_heartbeat(hb(5, boot=2))[0]        # replay
    assert not m.on_heartbeat(hb(4, boot=2))[0]        # older
    assert not m.on_heartbeat(hb(100, boot=1))[0]      # older boot
    assert m.on_heartbeat(hb(0, boot=3))[0]            # reboot resets seq
    assert m.devices[MAC].rejected == 3


def test_low_rssi_warning():
    m, c = make_monitor()
    seq = 0

    def beat(rssi):
        nonlocal seq
        _, evs = m.on_heartbeat(hb(seq, rssi=rssi))
        seq += 1
        c.t += 10
        return [e.kind for e in evs]

    kinds = [k for _ in range(30) for k in beat(-85)]
    assert kinds == []                                  # < 5 min
    assert beat(-85) == ["low_rssi"]                    # 300 s held
    assert [k for _ in range(50) for k in beat(-85)] == []   # no repeat within an hour
    assert beat(-70) == ["rssi_ok"]


def test_brief_dip_does_not_warn():
    m, c = make_monitor()
    for i in range(100):
        rssi = -85 if i % 10 else -75
        _, evs = m.on_heartbeat(hb(i, rssi=rssi))
        assert evs == []
        c.t += 10


# ------------------------------------------------------------------ serial configure

class FakeLink:
    """Emulates firmware/src/console.cpp set/get semantics."""

    def __init__(self, corrupt=None):
        self.s = {"ssid": "", "pass": "", "name": "Sump pump controller", "int": 10, "thr": 90, "key": b"",
                  "ping": "", "ant": 0}
        self.corrupt = corrupt

    def command(self, cmd, timeout=3, **f):
        assert cmd == "set"
        for k in ("ssid", "pass", "name", "int", "thr", "ping", "ant"):
            if k in f:
                self.s[k] = f[k]
        if "key" in f:
            self.s["key"] = bytes.fromhex(f["key"])
        if self.corrupt:
            self.s[self.corrupt] = "garbage"
        return {"ok": True}

    def get(self):
        return {"ok": True, "mac": MAC, "ssid": self.s["ssid"], "name": self.s["name"], "int": self.s["int"],
                "thr": self.s["thr"], "pass_fp": protocol.fingerprint(self.s["pass"].encode()),
                "ping_fp": protocol.fingerprint(self.s["ping"].encode()), "ant": self.s["ant"],
                "key_fp": protocol.fingerprint(self.s["key"]) if isinstance(self.s["key"], bytes) else "x"}


def test_configure_verifies_readback():
    link = FakeLink()
    serial_link.configure(link, ssid="Home", password="hunter22", name="Basement", interval_s=10,
                          threshold_s=90, key=KEY, ping_url="https://hc-ping.com/abc")
    assert link.s["key"] == KEY and link.s["ping"] == "https://hc-ping.com/abc"


@pytest.mark.parametrize("field,label", [("name", "device name"), ("key", "pairing key"),
                                         ("pass", "WiFi password"), ("ping", "cloud check-in")])
def test_configure_detects_mismatch(field, label):
    with pytest.raises(serial_link.DeviceError, match=label):
        serial_link.configure(FakeLink(corrupt=field), ssid="Home", password="hunter22", name="Basement",
                              interval_s=10, threshold_s=90, key=KEY)


# ------------------------------------------------------------------ firmware bundle

from sump_monitor import firmware_bundle  # noqa: E402


@pytest.mark.parametrize("chip", ["esp32s3", "esp32c6"])
def test_bundle_present_and_preserves_nvs(chip):
    b = firmware_bundle.load_bundle(chip)
    assert b is not None and b.chip == chip and b.version >= 3
    offsets = {name.name: int(off, 16) for off, name in b.files}
    assert offsets == {"bootloader.bin": 0x0, "partitions.bin": 0x8000, "boot_app0.bin": 0xE000,
                       "firmware.bin": 0x10000}
    # Nothing may be written into NVS (0x9000-0xDFFF): settings must survive an update.
    for off, path in b.files:
        start, end = int(off, 16), int(off, 16) + path.stat().st_size
        assert end <= 0x9000 or start >= 0xE000, path.name


def test_supported_boards_and_chip_detection():
    assert set(firmware_bundle.supported()) == {"esp32s3", "esp32c6"}
    assert firmware_bundle.load_bundle("esp32c3") is None
    assert firmware_bundle.parse_chip("Connecting...\nConnected to ESP32-C6 on /dev/x:\nChip type: ESP32-C6") == "esp32c6"
    assert firmware_bundle.parse_chip("Connected to ESP32-S3 on COM5:") == "esp32s3"
    assert firmware_bundle.parse_chip("Connected to ESP32 on COM5:") == "esp32"
    assert firmware_bundle.parse_chip("A fatal error occurred: Failed to connect") is None


def test_esptool_args():
    b = firmware_bundle.load_bundle("esp32s3")
    a = firmware_bundle.esptool_args(b, "/dev/cu.test")
    assert a[:4] == ["--chip", "esp32s3", "--port", "/dev/cu.test"] and "usb-reset" in a
    assert "--erase-all" not in a
    assert "--erase-all" in firmware_bundle.esptool_args(b, "/dev/cu.test", erase_all=True)


def test_progress_parser():
    pp = firmware_bundle.ProgressParser(firmware_bundle.load_bundle("esp32s3"))
    for line in ["Connecting...", "Writing at 0x00004e10 ━━━ 100.0% 12.71kB/12.71kB",
                 "Wrote 19984 bytes (13011 compressed) at 0x00000000", "Hash of data verified.",
                 "Wrote 3072 bytes", "Wrote 8192 bytes", "Writing at 0x0001bfac ╸ 50.0% 16.00kB/650.08kB"]:
        pp.feed(line)
    assert 45 < pp.percent < 55 and "part 4 of 4" in pp.status
    pp.feed("Wrote 1027312 bytes")
    pp.feed("Hard resetting via RTS pin...")
    assert pp.percent == 100


def test_unverified_decode_and_no_counter_enforcement():
    data = protocol.encode(hb(5, boot=3), b"some other key" * 2)
    got = protocol.decode_unverified(data)
    assert got.boot == 3 and got.seq == 5
    c = Clock()
    m = Monitor(clock=c.mono, wall=c.wall, enforce_counter=False)
    m.add_device(MAC, "B", 30)
    assert m.on_heartbeat(hb(5, boot=3))[0]
    assert m.on_heartbeat(hb(0, boot=1))[0]          # settings erased → counter restarted; still shown


def test_alert_delay_maps_to_grace():
    from sump_monitor import cloud
    assert cloud.grace_for(180) == 120 and cloud.grace_for(120) == 60 and cloud.grace_for(30) == 60


def test_old_global_disarm_migrates_to_each_device(tmp_path, monkeypatch):
    import json as _json
    from sump_monitor import config
    monkeypatch.setattr(config, "config_path", lambda: tmp_path / "config.json")
    (tmp_path / "config.json").write_text(_json.dumps(
        {"armed": False, "devices": {MAC: {"mac": MAC, "name": "B"}}}))
    assert config.load().devices[MAC].armed is False
    (tmp_path / "config.json").write_text(_json.dumps({"devices": {MAC: {"mac": MAC, "name": "B"}}}))
    assert config.load().devices[MAC].armed is True


def test_configure_external_antenna_verified():
    link = FakeLink()
    serial_link.configure(link, ssid="Home", password="hunter22", name="B", interval_s=10, threshold_s=180,
                          key=KEY, antenna=1)
    assert link.s["ant"] == 1
    link = FakeLink(corrupt="ant")
    with pytest.raises(serial_link.DeviceError, match="antenna"):
        serial_link.configure(link, ssid="Home", password="hunter22", name="B", interval_s=10, threshold_s=180,
                              key=KEY, antenna=1)
