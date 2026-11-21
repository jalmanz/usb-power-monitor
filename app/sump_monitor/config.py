"""Non-secret settings (JSON file) and secrets (OS credential store via keyring)."""
from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

import keyring
import platformdirs

from . import APP_NAME

# SUMPMON_PROFILE isolates config/log/keyring entries (used for testing alongside a real install).
_PROFILE = os.environ.get("SUMPMON_PROFILE", "").strip()
KEYRING_SERVICE = APP_NAME + (f"-{_PROFILE}" if _PROFILE else "")

DEFAULT_INTERVAL_S = 10
DEFAULT_THRESHOLD_S = 90
LOW_RSSI_DBM = -80


def data_dir() -> Path:
    name = APP_NAME + (f"-{_PROFILE}" if _PROFILE else "")
    d = Path(platformdirs.user_data_dir(name, appauthor=False, roaming=True))
    d.mkdir(parents=True, exist_ok=True)
    return d


def config_path() -> Path:
    return data_dir() / "config.json"


def log_path() -> Path:
    return data_dir() / "events.log"


def email_queue_path() -> Path:
    return data_dir() / "email_queue.json"


@dataclass
class DeviceConfig:
    mac: str
    name: str
    threshold_s: int = DEFAULT_THRESHOLD_S
    interval_s: int = DEFAULT_INTERVAL_S
    # Highest authenticated counter seen, for replay/stale rejection.
    last_boot: int = 0
    last_seq: int = -1
    paired_at: str = ""
    # Cloud check-in (healthchecks.io): check UUID, the URL the device pings, and whether the
    # device has been given that URL over USB yet.
    cloud_uuid: str = ""
    cloud_ping_url: str = ""
    cloud_on_device: bool = False


@dataclass
class AppConfig:
    recipients: str = ""             # comma-separated
    smtp_sender: str = ""            # Gmail address
    armed: bool = True
    keep_awake: bool = True          # prevent idle sleep so the computer can receive heartbeats
    cloud_enabled: bool = False      # healthchecks.io cloud check-in (API key lives in keyring)
    low_rssi_dbm: int = LOW_RSSI_DBM
    devices: dict[str, DeviceConfig] = field(default_factory=dict)

    def recipient_list(self) -> list[str]:
        return [r.strip() for r in self.recipients.replace(";", ",").split(",") if r.strip()]


_lock = threading.Lock()


def load() -> AppConfig:
    p = config_path()
    if not p.exists():
        return AppConfig()
    try:
        raw = json.loads(p.read_text("utf-8"))
    except (OSError, ValueError):
        # Keep the unreadable file for inspection; start fresh rather than crash.
        p.replace(p.with_suffix(".corrupt.json"))
        return AppConfig()
    known = {f for f in AppConfig.__dataclass_fields__ if f != "devices"}
    cfg = AppConfig(**{k: v for k, v in raw.items() if k in known})
    dev_fields = set(DeviceConfig.__dataclass_fields__)
    for mac, d in (raw.get("devices") or {}).items():
        cfg.devices[mac] = DeviceConfig(**{k: v for k, v in d.items() if k in dev_fields})
    return cfg


def save(cfg: AppConfig) -> None:
    data = asdict(cfg)
    p = config_path()
    tmp = p.with_suffix(".tmp")
    with _lock:
        tmp.write_text(json.dumps(data, indent=2), "utf-8")
        os.replace(tmp, p)


# ---------------------------------------------------------------- secrets
# Reads never raise: if the OS credential store refuses (e.g. the user clicks "Deny" on the macOS
# keychain prompt) the secret is treated as missing and the app keeps running. Names of secrets that
# could not be read are collected in unreadable_secrets so the UI can explain.

unreadable_secrets: set[str] = set()


def _get(account: str) -> str | None:
    try:
        return keyring.get_password(KEYRING_SERVICE, account)
    except Exception:  # noqa: BLE001 — keyring backends raise various types on denial/lock
        unreadable_secrets.add(account)
        return None


def _delete(account: str) -> None:
    try:
        keyring.delete_password(KEYRING_SERVICE, account)
    except Exception:  # noqa: BLE001 — missing or inaccessible; nothing more to do
        pass


def _set(account: str, value: str) -> None:
    """Store a secret. If an old copy can't be updated (access denied), replace it."""
    try:
        keyring.set_password(KEYRING_SERVICE, account, value)
    except Exception:  # noqa: BLE001
        _delete(account)
        keyring.set_password(KEYRING_SERVICE, account, value)
    unreadable_secrets.discard(account)

def get_smtp_password(sender: str) -> str | None:
    if not sender:
        return None
    return _get(f"smtp:{sender.lower()}")


def set_smtp_password(sender: str, password: str) -> None:
    _set(f"smtp:{sender.lower()}", password)


def get_pairing_key(mac: str) -> bytes | None:
    v = _get(f"pairing:{mac}")
    if not v:
        return None
    try:
        return bytes.fromhex(v)
    except ValueError:
        return None


def set_pairing_key(mac: str, key: bytes) -> None:
    _set(f"pairing:{mac}", key.hex())


def delete_pairing_key(mac: str) -> None:
    _delete(f"pairing:{mac}")


def get_cloud_key() -> str | None:
    return _get("healthchecks:api_key")


def set_cloud_key(key: str) -> None:
    _set("healthchecks:api_key", key)


def delete_cloud_key() -> None:
    _delete("healthchecks:api_key")
