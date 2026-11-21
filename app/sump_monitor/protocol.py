"""Heartbeat wire format shared with the firmware (firmware/src/main.cpp).

Datagram:  <compact JSON> "." <64 lowercase hex chars>
The hex is HMAC-SHA256(pairing_key, JSON bytes exactly as received).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass

UDP_PORT = 47268
PROTO_VERSION = 1
FW_NAME = "sumpmon"
KEY_LEN = 32
MAX_DATAGRAM = 1024

_MAC_RE = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")


@dataclass(frozen=True)
class Heartbeat:
    mac: str
    name: str
    uptime_ms: int
    rssi: int
    boot: int
    seq: int
    interval_s: int
    threshold_s: int

    @property
    def counter(self) -> tuple[int, int]:
        """Monotonic counter: boot number (persisted on device) then per-boot sequence."""
        return (self.boot, self.seq)


class PacketError(ValueError):
    pass


def normalize_mac(mac: str) -> str:
    mac = mac.strip().upper().replace("-", ":")
    if not _MAC_RE.match(mac):
        raise PacketError(f"bad MAC {mac!r}")
    return mac


def split_packet(data: bytes) -> tuple[bytes, str, dict]:
    """Split a datagram into (payload bytes, signature hex, decoded fields). Not yet verified."""
    if len(data) > MAX_DATAGRAM:
        raise PacketError("datagram too large")
    dot = data.rfind(b".")
    if dot <= 0:
        raise PacketError("no signature")
    payload, sig = data[:dot], data[dot + 1:]
    if len(sig) != 64:
        raise PacketError("bad signature length")
    try:
        sig_hex = sig.decode("ascii").lower()
        int(sig_hex, 16)
        fields = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise PacketError(f"malformed: {e}") from None
    if not isinstance(fields, dict):
        raise PacketError("payload is not an object")
    return payload, sig_hex, fields


def sign(payload: bytes, key: bytes) -> str:
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def verify(payload: bytes, sig_hex: str, key: bytes) -> bool:
    return hmac.compare_digest(sign(payload, key), sig_hex)


def _int(fields: dict, name: str) -> int:
    v = fields.get(name)
    if not isinstance(v, int) or isinstance(v, bool):
        raise PacketError(f"missing/invalid {name}")
    return v


def peek_mac(fields: dict) -> str:
    mac = fields.get("mac")
    if not isinstance(mac, str):
        raise PacketError("missing mac")
    return normalize_mac(mac)


def decode(data: bytes, key_for_mac) -> Heartbeat:
    """Parse and authenticate a datagram.

    key_for_mac(mac) -> bytes | None. Raises PacketError (unknown device, bad signature, ...).
    """
    payload, sig_hex, fields = split_packet(data)
    mac = peek_mac(fields)
    key = key_for_mac(mac)
    if key is None:
        raise UnknownDevice(mac, str(fields.get("name", "")))
    if not verify(payload, sig_hex, key):
        raise BadSignature(mac)
    if fields.get("v") != PROTO_VERSION:
        raise PacketError(f"unsupported protocol version {fields.get('v')!r}")
    name = fields.get("name")
    return Heartbeat(
        mac=mac,
        name=name if isinstance(name, str) else "",
        uptime_ms=_int(fields, "up"),
        rssi=_int(fields, "rssi"),
        boot=_int(fields, "boot"),
        seq=_int(fields, "seq"),
        interval_s=_int(fields, "int"),
        threshold_s=_int(fields, "thr"),
    )


def decode_unverified(data: bytes) -> Heartbeat:
    """Parse a datagram without checking its signature (display/troubleshooting use only)."""
    _payload, _sig, fields = split_packet(data)
    name = fields.get("name")
    return Heartbeat(mac=peek_mac(fields), name=name if isinstance(name, str) else "",
                     uptime_ms=_int(fields, "up"), rssi=_int(fields, "rssi"), boot=_int(fields, "boot"),
                     seq=_int(fields, "seq"), interval_s=_int(fields, "int"), threshold_s=_int(fields, "thr"))


def encode(hb: Heartbeat, key: bytes) -> bytes:
    """Build a datagram the same way the firmware does (used by tests and tools/fake_device.py)."""
    payload = json.dumps(
        {"v": PROTO_VERSION, "mac": hb.mac, "name": hb.name, "up": hb.uptime_ms, "rssi": hb.rssi,
         "boot": hb.boot, "seq": hb.seq, "int": hb.interval_s, "thr": hb.threshold_s},
        separators=(",", ":"),
    ).encode()
    return payload + b"." + sign(payload, key).encode()


def fingerprint(data: bytes) -> str:
    """Same as firmware fingerprint(): first 8 bytes of SHA-256 as hex."""
    return hashlib.sha256(data).hexdigest()[:16]


class UnknownDevice(PacketError):
    def __init__(self, mac: str, name: str):
        super().__init__(f"unpaired device {mac}")
        self.mac = mac
        self.name = name


class BadSignature(PacketError):
    def __init__(self, mac: str):
        super().__init__(f"bad signature from {mac}")
        self.mac = mac
