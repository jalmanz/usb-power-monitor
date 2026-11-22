"""Build a double-clickable app with PyInstaller (run on the OS you are building for).

    python tools/build_standalone.py            # build only
    python tools/build_standalone.py --install  # macOS: also copy to /Applications

macOS  -> dist/Wattchdog.app
Windows-> dist/Wattchdog/Wattchdog.exe
"""
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
NAME = "Wattchdog"
OLD_NAMES = ["USB Power Monitor", "Sump Monitor", "SumpMonitor"]
sys.path.insert(0, str(APP))
sys.path.insert(0, str(APP / "tools"))
from sump_monitor import __version__  # noqa: E402

icon = APP / "assets" / ("icon.icns" if sys.platform == "darwin" else "icon.ico")
args = [
    sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed", "--clean",
    "--name", NAME,
    "--icon", str(icon),
    "--osx-bundle-identifier", "com.sumpmonitor.app",
    "--collect-data", "certifi",
    "--collect-all", "esptool",                       # flasher stubs + chip definitions
    "--add-data", f"{APP / 'sump_monitor' / 'firmware'}{os.pathsep}sump_monitor/firmware",
    "--distpath", str(APP / "dist"), "--workpath", str(APP / "build"), "--specpath", str(APP / "build"),
    str(APP / "run_app.py"),
]
if subprocess.call(args, cwd=APP):
    sys.exit("PyInstaller failed")

if sys.platform == "darwin":
    bundle = APP / "dist" / f"{NAME}.app"
    plist_path = bundle / "Contents" / "Info.plist"
    plist = plistlib.loads(plist_path.read_bytes())
    plist.update({
        "CFBundleShortVersionString": __version__,
        "CFBundleVersion": __version__,
        "NSHumanReadableCopyright": "",
        # Shown in the macOS "find devices on your local network" prompt (macOS 15+).
        "NSLocalNetworkUsageDescription":
            "Wattchdog listens for heartbeats from your Wattchdog devices on your home network.",
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
    })
    plist_path.write_bytes(plistlib.dumps(plist))
    # Sign with a stable local identity. Keychain access grants are tied to the app's signature; an
    # ad-hoc signature changes on every build, which made macOS ask for the keychain password again
    # after each rebuild. A fixed self-signed certificate keeps the app's identity the same.
    from signing import ensure_identity          # noqa: E402  (tools/signing.py)
    identity, keychain = ensure_identity()
    subprocess.check_call(["codesign", "--force", "--deep", "--sign", identity, "--keychain", keychain,
                           str(bundle)])
    print(f"Built {bundle}")

    if "--install" in sys.argv:
        for old in OLD_NAMES:                       # remove copies installed under earlier names
            old_app = Path("/Applications") / f"{old}.app"
            if old_app.exists():
                shutil.rmtree(old_app)
                print(f"Removed old {old_app}")
        dest = Path("/Applications") / bundle.name
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(bundle, dest, symlinks=True)
        print(f"Installed {dest}")
else:
    print(f"Built {APP / 'dist' / NAME / (NAME + '.exe')}")
