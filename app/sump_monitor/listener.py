"""UDP heartbeat listener thread."""
from __future__ import annotations

import socket
import sys
import threading
from typing import Callable

from .protocol import MAX_DATAGRAM, UDP_PORT


class UdpListener:
    def __init__(self, on_datagram: Callable[[bytes, str], None],
                 on_error: Callable[[str], None], port: int = UDP_PORT):
        self._on_datagram = on_datagram
        self._on_error = on_error
        self.port = port
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._thread = threading.Thread(target=self._run, name="udp-listener", daemon=True)

    def start(self) -> None:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        if sys.platform != "win32":     # on Windows SO_REUSEADDR allows port hijacking
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(1.0)
        s.bind(("", self.port))     # raises OSError if the port is unavailable
        self._sock = s
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(2)
        if self._sock:
            self._sock.close()

    def _run(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                data, addr = self._sock.recvfrom(MAX_DATAGRAM + 1)
            except socket.timeout:
                continue
            except ConnectionResetError:
                continue            # Windows reports ICMP port-unreachable on UDP sockets
            except OSError as e:
                if self._stop.is_set():
                    return
                self._on_error(f"UDP receive error: {e}")
                self._stop.wait(1)
                continue
            self._on_datagram(data, addr[0])
