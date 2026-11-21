"""Human-readable text for events: log lines, notifications, and emails."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .monitor import Event


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    s = int(round(seconds))
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    if d:
        return f"{d}d {h}h {m:02d}m"
    if h:
        return f"{h}h {m:02d}m {s:02d}s"
    if m:
        return f"{m}m {s:02d}s"
    return f"{s}s"


def fmt_uptime(ms: int | None) -> str:
    return "unknown" if ms is None else fmt_duration(ms / 1000)


def fmt_time(t: datetime | None) -> str:
    return t.strftime("%Y-%m-%d %H:%M:%S") if t else "never (since app start)"


@dataclass
class AlertText:
    title: str          # notification title / email subject
    short: str          # notification body / popup text
    detail: str         # email body / log line detail


def alert_text(ev: Event) -> AlertText:
    tag = "[TEST] " if ev.test else ""
    who = f"Sump pump controller “{ev.name}”"
    if ev.kind == "lost":
        title = f"{tag}Sump pump controller: power/heartbeat lost"
        short = (f"{who} stopped sending heartbeats. The controller may have lost power. "
                 f"Last heartbeat: {fmt_time(ev.last_heartbeat)}.")
        detail = (f"{who} ({ev.mac}): power/heartbeat lost.\n"
                  f"Detected: {fmt_time(ev.when)}\n"
                  f"Last heartbeat: {fmt_time(ev.last_heartbeat)} ({fmt_duration(ev.outage_s)} ago)\n"
                  f"Last known ESP32 uptime: {fmt_uptime(ev.last_uptime_ms)}\n\n"
                  "Check the sump pump controller, its outlet/breaker, and the basement WiFi.")
    elif ev.kind == "restored":
        if ev.rebooted is True:
            cause = "The monitor rebooted during the outage, which means the controller's USB power was cut."
        elif ev.rebooted is False:
            cause = ("The monitor did NOT reboot, so USB power stayed on; this was most likely a "
                     "WiFi/network dropout rather than a power loss.")
        else:
            cause = ""
        title = f"{tag}Sump pump controller: power/heartbeat restored"
        short = (f"{who} is sending heartbeats again. Outage lasted {fmt_duration(ev.outage_s)}.")
        detail = (f"{who} ({ev.mac}): power/heartbeat restored.\n"
                  f"Restored: {fmt_time(ev.when)}\n"
                  f"Outage duration: {fmt_duration(ev.outage_s)}\n"
                  f"Current ESP32 uptime: {fmt_uptime(ev.uptime_ms)}\n"
                  + (f"\n{cause}" if cause else ""))
    elif ev.kind == "low_rssi":
        title = f"{tag}Sump pump monitor: weak WiFi signal"
        short = f"{who} WiFi signal is weak ({ev.rssi} dBm)."
        detail = f"{who} ({ev.mac}): WiFi signal {ev.rssi} dBm has stayed below the limit for 5+ minutes."
    elif ev.kind == "rssi_ok":
        title = f"{tag}Sump pump monitor: WiFi signal recovered"
        short = f"{who} WiFi signal recovered ({ev.rssi} dBm)."
        detail = short
    else:
        title = short = detail = f"{ev.kind}: {ev.name}"
    return AlertText(title, short, detail)


def log_line(ev: Event) -> tuple[str, str]:
    """(LEVEL TAG, single-line message) for the event log."""
    tag = "TEST " if ev.test else ""
    who = f"Sump pump controller “{ev.name}” ({ev.mac})"
    if ev.kind == "lost":
        return (f"{tag}HEARTBEAT LOST",
                f"{who}: power/heartbeat lost. Last heartbeat {fmt_time(ev.last_heartbeat)}; "
                f"last known ESP32 uptime {fmt_uptime(ev.last_uptime_ms)}")
    if ev.kind == "restored":
        reboot = {True: "; ESP32 rebooted (power was cut)",
                  False: "; ESP32 did not reboot (likely WiFi dropout)"}.get(ev.rebooted, "")
        return (f"{tag}HEARTBEAT RESTORED",
                f"{who}: power/heartbeat restored. Outage duration {fmt_duration(ev.outage_s)}; "
                f"current ESP32 uptime {fmt_uptime(ev.uptime_ms)}{reboot}")
    if ev.kind == "low_rssi":
        return f"{tag}LOW RSSI", f"{who}: WiFi signal {ev.rssi} dBm below limit for 5+ minutes"
    if ev.kind == "rssi_ok":
        return f"{tag}RSSI OK", f"{who}: WiFi signal recovered ({ev.rssi} dBm)"
    return ev.kind.upper(), who
