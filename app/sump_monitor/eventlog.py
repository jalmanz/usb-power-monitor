"""Plain-text event log with rotation. Thread-safe; listeners get each new line."""
from __future__ import annotations

import logging
import threading
from collections import deque
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable


class EventLog:
    def __init__(self, path: Path):
        self.path = path
        self._listeners: list[Callable[[str], None]] = []
        self._lock = threading.Lock()
        self._logger = logging.getLogger(f"sumpmon.events.{id(self)}")
        self._logger.propagate = False
        self._logger.setLevel(logging.INFO)
        handler = RotatingFileHandler(path, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%Y-%m-%d %H:%M:%S"))
        self._handler = handler
        self._logger.addHandler(handler)

    def add_listener(self, fn: Callable[[str], None]) -> None:
        self._listeners.append(fn)

    def write(self, tag: str, message: str) -> None:
        text = f"[{tag}] {message}"
        with self._lock:
            record = self._logger.makeRecord(self._logger.name, logging.INFO, "", 0, text, None, None)
            self._logger.handle(record)
            line = self._handler.format(record)
        for fn in self._listeners:
            fn(line)

    def tail(self, max_lines: int = 2000) -> list[str]:
        try:
            with open(self.path, encoding="utf-8", errors="replace") as f:
                return [ln.rstrip("\n") for ln in deque(f, maxlen=max_lines)]
        except FileNotFoundError:
            return []

    def close(self) -> None:
        self._handler.close()
        self._logger.removeHandler(self._handler)
