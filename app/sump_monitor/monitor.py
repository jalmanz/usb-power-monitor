"""Heartbeat state machine. Pure logic — no Qt, no I/O — so it can be unit tested.

Each paired device is WAITING (not yet seen since app start), OK, or LOST.
Events are always produced; the controller decides whether to log/alert based on armed state.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from .protocol import Heartbeat

WAITING, OK, LOST = "waiting", "ok", "lost"

LOW_RSSI_HOLD_S = 300        # RSSI must stay below the limit this long before warning
LOW_RSSI_REPEAT_S = 3600     # repeat the warning at most this often while it persists


@dataclass
class Event:
    kind: str                       # lost | restored | low_rssi | rssi_ok
    mac: str
    name: str
    when: datetime
    last_heartbeat: datetime | None = None
    last_uptime_ms: int | None = None
    uptime_ms: int | None = None
    outage_s: float | None = None
    rebooted: bool | None = None    # restored: device boot counter changed during the outage
    rssi: int | None = None
    test: bool = False


@dataclass
class DeviceState:
    mac: str
    name: str
    threshold_s: int
    last_counter: tuple[int, int]
    state: str = WAITING
    since_mono: float = 0.0                 # when tracking started (for WAITING timeout)
    last_seen_mono: float | None = None
    last_seen_wall: datetime | None = None
    last_uptime_ms: int | None = None
    last_boot: int | None = None
    rssi: int | None = None
    lost_at_wall: datetime | None = None
    boot_at_loss: int | None = None
    low_since_mono: float | None = None
    low_active: bool = False
    low_logged_mono: float = 0.0
    rejected: int = 0
    counter_dirty: bool = False


@dataclass
class Monitor:
    low_rssi_dbm: int = -80
    enforce_counter: bool = True        # reject replayed/stale (boot, seq) counters
    clock: Callable[[], float] = time.monotonic
    wall: Callable[[], datetime] = datetime.now
    devices: dict[str, DeviceState] = field(default_factory=dict)

    # -------------------------------------------------------- device set

    def add_device(self, mac: str, name: str, threshold_s: int, last_counter=(0, -1)) -> None:
        existing = self.devices.get(mac)
        if existing:
            existing.name, existing.threshold_s = name, threshold_s
            existing.last_counter = tuple(last_counter)
            return
        self.devices[mac] = DeviceState(mac=mac, name=name, threshold_s=threshold_s,
                                        last_counter=tuple(last_counter), since_mono=self.clock())

    def remove_device(self, mac: str) -> None:
        self.devices.pop(mac, None)

    def lost_devices(self) -> list[DeviceState]:
        return [d for d in self.devices.values() if d.state == LOST]

    # -------------------------------------------------------- inputs

    def on_heartbeat(self, hb: Heartbeat) -> tuple[bool, list[Event]]:
        """Returns (accepted, events). Rejects stale/replayed counters."""
        d = self.devices.get(hb.mac)
        if d is None:
            return False, []
        if self.enforce_counter and hb.counter <= d.last_counter:
            d.rejected += 1
            return False, []

        now, wall = self.clock(), self.wall()
        events: list[Event] = []
        d.last_counter = hb.counter
        d.counter_dirty = True

        if d.state == LOST:
            outage_from = d.last_seen_mono      # None if never seen since app start
            events.append(Event(
                kind="restored", mac=d.mac, name=d.name, when=wall,
                last_heartbeat=d.last_seen_wall,
                uptime_ms=hb.uptime_ms,
                outage_s=(now - outage_from) if outage_from is not None else None,
                rebooted=(hb.boot != d.boot_at_loss) if d.boot_at_loss is not None else None,
                rssi=hb.rssi,
            ))
            d.lost_at_wall = None
            d.boot_at_loss = None
        d.state = OK
        d.last_seen_mono, d.last_seen_wall = now, wall
        d.last_uptime_ms, d.last_boot, d.rssi = hb.uptime_ms, hb.boot, hb.rssi

        events.extend(self._rssi(d, hb.rssi, now, wall))
        return True, events

    def tick(self) -> list[Event]:
        now, wall = self.clock(), self.wall()
        events: list[Event] = []
        for d in self.devices.values():
            if d.state == LOST:
                continue
            ref = d.last_seen_mono if d.last_seen_mono is not None else d.since_mono
            if now - ref >= d.threshold_s:
                d.state = LOST
                d.lost_at_wall = wall
                d.boot_at_loss = d.last_boot
                d.low_since_mono = None
                events.append(Event(
                    kind="lost", mac=d.mac, name=d.name, when=wall,
                    last_heartbeat=d.last_seen_wall, last_uptime_ms=d.last_uptime_ms,
                    outage_s=now - ref,
                ))
        return events

    # -------------------------------------------------------- RSSI

    def _rssi(self, d: DeviceState, rssi: int, now: float, wall: datetime) -> list[Event]:
        if rssi < self.low_rssi_dbm:
            if d.low_since_mono is None:
                d.low_since_mono = now
            held = now - d.low_since_mono >= LOW_RSSI_HOLD_S
            due = not d.low_active or now - d.low_logged_mono >= LOW_RSSI_REPEAT_S
            if held and due:
                d.low_active, d.low_logged_mono = True, now
                return [Event(kind="low_rssi", mac=d.mac, name=d.name, when=wall, rssi=rssi)]
            return []
        d.low_since_mono = None
        if d.low_active:
            d.low_active = False
            return [Event(kind="rssi_ok", mac=d.mac, name=d.name, when=wall, rssi=rssi)]
        return []
