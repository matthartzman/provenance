"""The Anthropic API key, entered once in the panel and kept for this Windows user only.

Encrypted with Windows' own data protection (DPAPI, user scope): only the same Windows account on the same PC can read
it back, and it never sits on disk in plain text. On another system the key is kept for the running service only.
"""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path
from typing import Optional

KEY_FILE = "anthropic.key"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _crypt(data: bytes, protect: bool) -> bytes:
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(data, len(data))
    src, out = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out)):  # 0x1: never show a prompt
        raise OSError("Windows could not " + ("protect" if protect else "read") + " the key")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def can_store() -> bool:
    return sys.platform == "win32"


def save_key(home: Path, key: str) -> bool:
    """Keep the key for next time; False where it cannot be kept safely (it then lasts until the service stops)."""
    if not can_store():
        return False
    Path(home).mkdir(parents=True, exist_ok=True)
    (Path(home) / KEY_FILE).write_bytes(_crypt(key.encode("utf-8"), protect=True))
    return True


def load_key(home: Path) -> Optional[str]:
    path = Path(home) / KEY_FILE
    if not can_store() or not path.exists():
        return None
    try:
        return _crypt(path.read_bytes(), protect=False).decode("utf-8") or None
    except (OSError, UnicodeDecodeError):
        return None  # damaged, or written by another Windows account: ask again


def forget_key(home: Path) -> None:
    (Path(home) / KEY_FILE).unlink(missing_ok=True)
