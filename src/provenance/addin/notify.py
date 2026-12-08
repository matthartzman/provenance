"""The two things the service asks of Windows while it creates rewrites for all: do not sleep, and tell the author when
it is over. Both stay on this PC, use only what Windows has, and never raise: a run is worth more than either."""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Callable, Optional
from urllib.parse import unquote, urlparse

ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
# a toast has to name an installed program; Windows PowerShell is on every PC the add-in runs on
APP_ID = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"
# the title and text arrive in environment variables and are set as text, so nothing in a file name is ever run
SCRIPT = f"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$lines = $xml.GetElementsByTagName('text')
$lines.Item(0).AppendChild($xml.CreateTextNode($env:PROVENANCE_TOAST_TITLE)) | Out-Null
$lines.Item(1).AppendChild($xml.CreateTextNode($env:PROVENANCE_TOAST_TEXT)) | Out-Null
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{APP_ID}').Show([Windows.UI.Notifications.ToastNotification]::new($xml))
"""


def keep_awake(on: bool, call: Optional[Callable[[int], object]] = None) -> None:
    """Ask Windows not to sleep (``on``), or let it again. The request belongs to the calling thread."""
    try:
        if call is None:
            if sys.platform != "win32":
                return
            import ctypes

            call = ctypes.windll.kernel32.SetThreadExecutionState
        call(ES_CONTINUOUS | ES_SYSTEM_REQUIRED if on else ES_CONTINUOUS)
    except Exception:
        pass


def notify(title: str, text: str, run: Optional[Callable] = None) -> bool:
    """Show a Windows notification; False if it could not be shown."""
    try:
        done = (run or subprocess.run)(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", SCRIPT],
            env={**os.environ, "PROVENANCE_TOAST_TITLE": title, "PROVENANCE_TOAST_TEXT": text},
            capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return done.returncode == 0
    except Exception:
        return False


def _file_name(doc: str) -> str:
    """The file name of a document's path or web address, as Word gives it."""
    if doc.lower().startswith(("http:", "https:", "file:")):
        doc = unquote(urlparse(doc).path)
    return doc.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or "your document"


def run_end_message(state: str, done: int, total: int, doc: str, reason: str) -> tuple[str, str]:
    """The notification for a run that finished, or paused because the rewriter stopped answering."""
    if state == "paused":
        return "Provenance", f"Rewriting stopped after {done} of {total} paragraphs: {reason}"
    count = f"{total} paragraph{'' if total == 1 else 's'}"
    name = _file_name(doc)
    page = name.lower().endswith((".md", ".markdown", ".yaml", ".yml"))  # opened with Provenance check, not Word
    again = "Open it again with Provenance check" if page else "Reopen it"
    return "Provenance", f"Rewrites are ready for {name} ({count}). {again} and press Scan."
