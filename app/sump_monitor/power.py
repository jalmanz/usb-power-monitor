"""Keep the monitor responsive while it runs in the background.

macOS: App Nap throttles timers of apps with no visible window, which delays outage detection.
       An NSProcessInfo activity disables App Nap (and, if keep_awake, idle system sleep).
Windows: SetThreadExecutionState(ES_SYSTEM_REQUIRED) prevents idle sleep while monitoring.
A sleeping computer cannot receive heartbeats or send alerts, so keep_awake defaults to on.
The display is always allowed to turn off.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import sys

# NSActivityOptions
_NSActivityIdleSystemSleepDisabled = 1 << 20
_NSActivityUserInitiated = 0x00FFFFFF | _NSActivityIdleSystemSleepDisabled
_NSActivityUserInitiatedAllowingIdleSystemSleep = _NSActivityUserInitiated & ~_NSActivityIdleSystemSleepDisabled

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


class _MacActivity:
    def __init__(self):
        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Foundation.framework/Foundation")
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        self._objc = objc
        self._token = None
        self._pi = self._send(ctypes.c_void_p, [])(objc.objc_getClass(b"NSProcessInfo"), self._sel("processInfo"))

    def _sel(self, name: str):
        return self._objc.sel_registerName(name.encode())

    def _send(self, restype, argtypes):
        proto = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *argtypes)
        return proto(("objc_msgSend", self._objc))

    def begin(self, keep_awake: bool) -> None:
        self.end()
        opts = _NSActivityUserInitiated if keep_awake else _NSActivityUserInitiatedAllowingIdleSystemSleep
        reason = self._send(ctypes.c_void_p, [ctypes.c_char_p])(
            self._objc.objc_getClass(b"NSString"), self._sel("stringWithUTF8String:"),
            b"Monitoring sump pump controller heartbeats")
        token = self._send(ctypes.c_void_p, [ctypes.c_uint64, ctypes.c_void_p])(
            self._pi, self._sel("beginActivityWithOptions:reason:"), opts, reason)
        # The returned token is autoreleased; retain it or the activity ends when the pool drains.
        self._token = self._send(ctypes.c_void_p, [])(token, self._sel("retain"))

    def end(self) -> None:
        if self._token:
            self._send(None, [ctypes.c_void_p])(self._pi, self._sel("endActivity:"), self._token)
            self._send(None, [])(self._token, self._sel("release"))
            self._token = None


class PowerGuard:
    def __init__(self):
        self._mac: _MacActivity | None = None
        self.error: str | None = None

    def apply(self, keep_awake: bool) -> None:
        """Call from the main thread."""
        try:
            if sys.platform == "darwin":
                if self._mac is None:
                    self._mac = _MacActivity()
                self._mac.begin(keep_awake)
            elif sys.platform == "win32":
                flags = _ES_CONTINUOUS | (_ES_SYSTEM_REQUIRED if keep_awake else 0)
                ctypes.windll.kernel32.SetThreadExecutionState(flags)
        except Exception as e:  # noqa: BLE001 — never let this stop monitoring
            self.error = str(e)

    def release(self) -> None:
        try:
            if self._mac:
                self._mac.end()
            elif sys.platform == "win32":
                ctypes.windll.kernel32.SetThreadExecutionState(_ES_CONTINUOUS)
        except Exception:  # noqa: BLE001
            pass
