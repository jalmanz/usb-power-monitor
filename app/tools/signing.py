"""Stable local code-signing identity for macOS builds (see build_standalone.py).

Creates, once, a self-signed code-signing certificate in a dedicated keychain
(~/Library/Keychains/sumpmonitor-signing.keychain-db). It never touches the login keychain, so it
doesn't need the user's keychain password. The dedicated keychain's random password is kept in
~/Library/Application Support/SumpMonitor-build/ (mode 600). Not a Developer ID: Gatekeeper still
treats the app as unidentified (right-click > Open the first time), but its identity no longer changes
between builds.
"""
import secrets
import subprocess
import tempfile
from pathlib import Path

NAME = "Sump Pump Monitor Local Signing"
KEYCHAIN = Path.home() / "Library" / "Keychains" / "sumpmonitor-signing.keychain-db"
STATE = Path.home() / "Library" / "Application Support" / "SumpMonitor-build"


def _run(*args, **kw):
    return subprocess.run(list(args), check=True, capture_output=True, text=True, **kw)


def ensure_identity() -> tuple[str, str]:
    """Return (identity name, keychain path), creating them on first use."""
    STATE.mkdir(parents=True, exist_ok=True)
    pw_file = STATE / "signing-keychain-password"
    if KEYCHAIN.exists() and pw_file.exists():
        _run("security", "unlock-keychain", "-p", pw_file.read_text(), str(KEYCHAIN))
        return NAME, str(KEYCHAIN)

    password = secrets.token_hex(24)
    pw_file.write_text(password)
    pw_file.chmod(0o600)
    with tempfile.TemporaryDirectory(dir=STATE) as tmp:
        t = Path(tmp)
        cfg = t / "req.cnf"
        cfg.write_text(
            "[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n"
            f"[dn]\nCN={NAME}\n"
            "[ext]\nbasicConstraints=critical,CA:false\nkeyUsage=critical,digitalSignature\n"
            "extendedKeyUsage=critical,codeSigning\n")
        _run("/usr/bin/openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "7300",
             "-config", str(cfg), "-keyout", str(t / "key.pem"), "-out", str(t / "cert.pem"))
        p12_pw = secrets.token_hex(8)
        _run("/usr/bin/openssl", "pkcs12", "-export", "-inkey", str(t / "key.pem"), "-in", str(t / "cert.pem"),
             "-name", NAME, "-out", str(t / "id.p12"), "-passout", f"pass:{p12_pw}")
        if KEYCHAIN.exists():
            KEYCHAIN.unlink()
        _run("security", "create-keychain", "-p", password, str(KEYCHAIN))
        _run("security", "set-keychain-settings", str(KEYCHAIN))           # no auto-lock
        _run("security", "unlock-keychain", "-p", password, str(KEYCHAIN))
        _run("security", "import", str(t / "id.p12"), "-k", str(KEYCHAIN), "-P", p12_pw,
             "-T", "/usr/bin/codesign")
        _run("security", "set-key-partition-list", "-S", "apple-tool:,apple:,codesign:", "-s",
             "-k", password, str(KEYCHAIN))
    return NAME, str(KEYCHAIN)
