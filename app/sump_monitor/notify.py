"""OS desktop notifications (macOS Notification Center / Windows toast)."""
from __future__ import annotations

import subprocess
import sys

from PySide6.QtWidgets import QSystemTrayIcon

_APPLESCRIPT = [
    "on run argv",
    'display notification (item 2 of argv) with title (item 1 of argv) sound name "Sosumi"',
    "end run",
]


def desktop_notify(title: str, message: str, tray: QSystemTrayIcon | None) -> None:
    if sys.platform == "darwin":
        # osascript works for unbundled Python and for the PyInstaller .app alike.
        # Text is passed as argv, never interpolated into the script.
        args = ["osascript"]
        for line in _APPLESCRIPT:
            args += ["-e", line]
        try:
            subprocess.Popen(args + [title, message], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            pass
    if tray is not None and tray.isVisible() and QSystemTrayIcon.supportsMessages():
        tray.showMessage(title, message, QSystemTrayIcon.MessageIcon.Critical, 30000)
