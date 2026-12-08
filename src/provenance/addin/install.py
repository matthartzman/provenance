"""One-time setup for the Word add-in: a localhost certificate, the manifest, and the sideload entry.

Everything lives in ``~/.provenance/addin`` (outside the repository and outside OneDrive). Word needs the add-in
page over HTTPS even on this PC, so we make a small local certificate authority, trust it for the current user
(Windows shows one prompt), and sign a certificate for ``localhost`` with it.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import struct
import subprocess
import sys
from pathlib import Path

ADDIN_HOME = Path.home() / ".provenance" / "addin"
ADDIN_ID = "6f1c2a7e-3b9d-4c55-9a51-2f0d8e6b7c41"  # fixed, so reinstalling replaces rather than duplicates
DEFAULT_PORT = 47811
STATIC = Path(__file__).parent / "static"
SIDELOAD_KEY = r"Software\Microsoft\Office\16.0\WEF\Developer"
CARD_TITLES = {
    "strong": "Strong resemblance to AI text",
    "mild": "Mild resemblance to AI text",
    "weak": "Weak resemblance to AI text",
}


def _still_valid(crt: Path, days: int = 30) -> bool:
    from cryptography import x509

    try:
        cert = x509.load_pem_x509_certificate(crt.read_bytes())
    except (OSError, ValueError):
        return False
    return cert.not_valid_after_utc - dt.datetime.now(dt.timezone.utc) > dt.timedelta(days=days)


def make_certificate(home: Path = ADDIN_HOME) -> tuple[Path, Path]:
    """Return (localhost.crt, localhost.key), signed by a local CA in ``ca.crt``; reused while valid 30+ days."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    home.mkdir(parents=True, exist_ok=True)
    crt, key, ca_crt = home / "localhost.crt", home / "localhost.key", home / "ca.crt"
    if crt.exists() and key.exists() and ca_crt.exists() and _still_valid(crt):
        return crt, key

    now = dt.datetime.now(dt.timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Provenance add-in local CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=730))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=729))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    ca_crt.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    crt.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key.write_bytes(
        leaf_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return crt, key


def write_manifest(home: Path = ADDIN_HOME, port: int = DEFAULT_PORT, page: str = "taskpane.html") -> Path:
    """Fill the manifest template with the local address and the card titles; return its path."""
    home.mkdir(parents=True, exist_ok=True)
    xml = (STATIC / "manifest.template.xml").read_text(encoding="utf-8")
    base = f"https://localhost:{port}"
    for k, v in {
        "{ID}": ADDIN_ID,
        "{BASE}": base,
        "{PAGE}": page,
        "{TITLE_STRONG}": CARD_TITLES["strong"],
        "{TITLE_MILD}": CARD_TITLES["mild"],
        "{TITLE_WEAK}": CARD_TITLES["weak"],
    }.items():
        xml = xml.replace(k, v)
    out = home / "manifest.xml"
    out.write_text(xml, encoding="utf-8")
    return out


def register_sideload(manifest: Path) -> None:
    """Tell Word on this PC to load the add-in from ``manifest`` (current user only)."""
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, SIDELOAD_KEY) as k:
        winreg.SetValueEx(k, ADDIN_ID, 0, winreg.REG_SZ, str(manifest))


def unregister_sideload() -> None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, SIDELOAD_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, ADDIN_ID)
    except FileNotFoundError:
        pass


def trust_certificate(ca_crt: Path) -> bool:
    """Add the local CA to the current user's trusted roots; Windows asks the user. False if declined or failed."""
    if sys.platform != "win32":
        return False
    r = subprocess.run(["certutil", "-user", "-addstore", "Root", str(ca_crt)], capture_output=True, text=True)
    return r.returncode == 0


def untrust_certificate() -> bool:
    if sys.platform != "win32":
        return False
    r = subprocess.run(["certutil", "-user", "-delstore", "Root", "Provenance add-in local CA"], capture_output=True, text=True)
    return r.returncode == 0


# ---------------------------------------------------------------- the "Provenance check" desktop icon

_SHORTCUT = "(Join-Path ([Environment]::GetFolderPath('Desktop')) 'Provenance check.lnk')"
# paths go in through environment variables, so nothing in a folder's name is read as part of the script
_MAKE_SHORTCUT = f"""$ErrorActionPreference = 'Stop'
$s = (New-Object -ComObject WScript.Shell).CreateShortcut({_SHORTCUT})
$s.TargetPath = $env:PV_TARGET
$s.Arguments = '-m provenance.addin.launch'
$s.WorkingDirectory = $env:PV_ROOT
$s.IconLocation = $env:PV_ICON
$s.Description = 'Check a web page before posting it'
$s.Save()"""
_DROP_SHORTCUT = f"$ErrorActionPreference = 'Stop'; $p = {_SHORTCUT}; if (Test-Path -LiteralPath $p) {{ Remove-Item -LiteralPath $p }}"


def write_ico(out: Path) -> Path:
    """A Windows icon holding the add-in's PNGs (Windows reads PNG pictures inside an .ico)."""
    pictures = [(size, (STATIC / f"icon-{size}.png").read_bytes()) for size in (16, 32, 64, 80)]
    entries, at = b"", 6 + 16 * len(pictures)
    for size, png in pictures:
        entries += struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(png), at)
        at += len(png)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(struct.pack("<HHH", 0, 1, len(pictures)) + entries + b"".join(png for _, png in pictures))
    return out


def create_check_shortcut(root: Path, home: Path = ADDIN_HOME, run=subprocess.run) -> bool:
    """Put "Provenance check" on the desktop; it starts in ``root``, where the calibration is."""
    env = {**os.environ, "PV_TARGET": str(Path(sys.executable).with_name("pythonw.exe")), "PV_ROOT": str(root),
           "PV_ICON": str(write_ico(Path(home) / "check.ico"))}
    r = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _MAKE_SHORTCUT], env=env, capture_output=True, text=True)
    return r.returncode == 0


def remove_check_shortcut(run=subprocess.run) -> bool:
    r = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _DROP_SHORTCUT], capture_output=True, text=True)
    return r.returncode == 0
