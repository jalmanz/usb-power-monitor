"""Entry point: python -m sump_monitor"""
from __future__ import annotations

import sys

from PySide6.QtCore import QLockFile
from PySide6.QtWidgets import QApplication, QMessageBox

from . import APP_DISPLAY_NAME, APP_NAME, config


def run_esptool(args: list[str]) -> int:
    """Child-process mode used by the firmware installer (see firmware_bundle.py)."""
    import os
    # A windowed program (pythonw.exe, a PyInstaller --windowed build) may start with no stdout/stderr.
    # Progress output is then lost, but flashing must still work and report its exit code.
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is None:
            setattr(sys, name, open(os.devnull, "w"))
        else:
            stream.reconfigure(line_buffering=True)
    import esptool
    try:
        esptool.main(args)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 1
    except Exception as e:  # noqa: BLE001 — report any esptool failure to the parent
        print(f"A fatal error occurred: {e}", flush=True)
        return 2
    return 0


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--esptool":
        return run_esptool(sys.argv[2:])
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_DISPLAY_NAME)

    lock = QLockFile(str(config.data_dir() / "app.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        QMessageBox.information(None, APP_DISPLAY_NAME,
                                "Sump Pump Monitor is already open.")
        return 0

    from .controller import Controller
    from .ui import MainWindow

    ctl = Controller()
    win = MainWindow(ctl)
    ctl.start()
    win.show()

    code = app.exec()
    ctl.shutdown()
    lock.unlock()
    return code


if __name__ == "__main__":
    sys.exit(main())
