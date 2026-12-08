"""The files open in the check page: which they are, the changes made to them, and undoing those changes."""

from __future__ import annotations

import hashlib
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Optional

from .core import para_hash
from .mdblock import Refused
from .mdfile import YAML_SUFFIXES, MarkdownFile

SUFFIXES = (".md", ".markdown", *YAML_SUFFIXES)
NOTHING_TO_UNDO = "There is nothing to undo."
CHANGED_ELSEWHERE = "The file was changed elsewhere since that change, so nothing was undone. Your editor's Undo may still reach it."


def _key(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


class Sessions:
    """Only a program that can read ``home`` (the launcher) can open a file: it sends the token written there."""

    def __init__(self, home: Path):
        self.home = Path(home)
        self.token = secrets.token_urlsafe(24)
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "launch.token").write_text(self.token, encoding="utf-8")
        self.files: dict[str, MarkdownFile] = {}
        self._undo: dict[str, list] = {}  # doc -> [(group, bytes before, version after, (hash before, hash after))]
        self.lock = threading.RLock()

    def open(self, path) -> str:
        path = Path(os.path.abspath(str(path)))
        if path.suffix.lower() not in SUFFIXES:
            raise ValueError("Provenance check opens .md, .markdown, .yaml and .yml files.")
        with self.lock:
            for doc, file in self.files.items():
                if _key(file.path) == _key(path):
                    file.reload()
                    return doc
            file = MarkdownFile(path)
            self._keep_a_copy(file)
            doc = secrets.token_urlsafe(8)
            self.files[doc], self._undo[doc] = file, []
        return doc

    def _keep_a_copy(self, file: MarkdownFile) -> None:
        """The file as it was before the page touched it."""
        folder = self.home / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        (folder / f"{file.path.stem}.{stamp}.{secrets.token_hex(2)}{file.path.suffix}").write_bytes(file.path.read_bytes())

    def get(self, doc: str) -> Optional[MarkdownFile]:
        return self.files.get(doc)

    def by_path(self, path: str) -> Optional[MarkdownFile]:
        if not path:
            return None
        return next((f for f in list(self.files.values()) if _key(f.path) == _key(path)), None)

    def write(self, doc: str, index: int, expect: str, text: str, group: str) -> None:
        with self.lock:
            file = self.files[doc]
            before = file.write(index, expect, text)
            hashes = (para_hash(expect), para_hash(file.listed()[index].text))
            self._undo[doc].append((group or secrets.token_hex(4), before, file.version, hashes))

    def can_undo(self, doc: str) -> bool:
        return bool(self._undo.get(doc))

    def undo(self, doc: str) -> list[tuple[str, str]]:
        """Take back the last change (every write of one click) and say which swaps that was, as (before, after) hashes.
        Refused when the file is not exactly as that change left it."""
        with self.lock:
            file, stack = self.files[doc], self._undo[doc]
            if not stack:
                raise Refused(NOTHING_TO_UNDO)
            file.reload()
            group, before, after, hashes = stack[-1]
            if file.version != after:
                raise Refused(CHANGED_ELSEWHERE)
            taken, undone = 1, [hashes]
            while taken < len(stack):
                earlier = stack[-1 - taken]
                if earlier[0] != group or earlier[2] != hashlib.sha1(before).hexdigest():
                    break  # another click, or the file was edited in between: going further would lose that edit
                before = earlier[1]
                undone.append(earlier[3])
                taken += 1
            file.save(before)
            del stack[-taken:]
        return undone
