"""Entry point: python -m sump_monitor"""
from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, QLockFile, QObject, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from . import APP_DISPLAY_NAME, APP_NAME, config


class _QuitWatcher(QObject):
    """An application-level Quit (OS shutdown/logout, Dock > Quit, Cmd+Q) must close without prompting."""

    def __init__(self, win):
        super().__init__()
        self.win = win

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Quit:
            self.win.quitting = True
        return False


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_DISPLAY_NAME)
    app.setQuitOnLastWindowClosed(False)      # keep monitoring from the tray/menu bar

    lock = QLockFile(str(config.data_dir() / "app.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        QMessageBox.information(None, APP_DISPLAY_NAME,
                                "Sump Pump Monitor is already running. Look for its icon in the "
                                + ("menu bar." if sys.platform == "darwin" else "system tray."))
        return 0

    from .controller import Controller
    from .ui import MainWindow

    ctl = Controller()
    win = MainWindow(ctl)
    quit_watcher = _QuitWatcher(win)
    app.installEventFilter(quit_watcher)
    ctl.start()
    if "--minimized" not in sys.argv:
        win.show()

    # macOS: clicking the Dock icon re-opens a hidden window.
    if sys.platform == "darwin":
        def on_state(state):
            if state == Qt.ApplicationState.ApplicationActive and not win.isVisible() \
                    and QGuiApplication.modalWindow() is None:
                win.show()
        app.applicationStateChanged.connect(on_state)

    code = app.exec()
    ctl.shutdown()
    lock.unlock()
    return code


if __name__ == "__main__":
    sys.exit(main())
