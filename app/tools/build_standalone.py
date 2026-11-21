"""Build a double-clickable app with PyInstaller (run on the OS you are building for).

    python tools/build_standalone.py
macOS  -> dist/Sump Pump Monitor.app
Windows-> dist/Sump Pump Monitor/Sump Pump Monitor.exe
"""
import subprocess
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
args = [
    sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed",
    "--name", "Sump Pump Monitor",
    "--osx-bundle-identifier", "com.sumpmonitor.app",
    "--collect-data", "certifi",
    "--distpath", str(APP / "dist"), "--workpath", str(APP / "build"), "--specpath", str(APP / "build"),
    str(APP / "run_app.py"),
]
sys.exit(subprocess.call(args, cwd=APP))
