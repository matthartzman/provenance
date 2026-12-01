"""Inventory of Word files on this PC, for choosing your own calibration writing.

Walks a folder (for example your synced OneDrive), reads every .docx and records what it
finds, so nothing depends on a search service. Nothing leaves your computer.

Per file: dates (file system and the dates Word saved inside the file), pages and words,
how much of the text sits in tables, who the file says created and last saved it, tracked
changes, and two cheap hints that a text may not be unaided human prose: Markdown
leftovers (``###``, ``**bold**`` markers) and the rate of stock AI phrasing. These are
prompts for you to look, never verdicts. Legacy .doc files are listed but cannot be read:
open them in Word and Save As .docx to include them.
"""

from __future__ import annotations

import csv
import os
import re
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Iterable, Optional

from .docx_io import DocxIntegrityError, italic_text, load
from .integrity import is_cloud_only
from .signals.lexicon import lexicon_features, load_lexicon
from .trail import read_doc_trail

# Folder names or file names (case-insensitive substrings) never opened unless you switch this off.
DEFAULT_SKIPS = (
    "recovery", "password", "passwords", "secret", "credential", "keys", "tax return", "taxes",
    "taxonomy of success - book",  # drafts of the manuscript under test: circular
)

_MARKDOWN = re.compile(r"^(?:#{1,6}\s|\s*[-*]\s+\*\*|\*\*[^*]+\*\*:?\s)", re.M)


@dataclass
class Row:
    path: str
    status: str  # ok, cloud-only, damaged, legacy-doc, skipped
    ext: str = ""
    file_modified: str = ""
    word_saved: str = ""  # modified date stored inside the file
    word_created: str = ""
    dates_disagree: bool = False
    pages: Optional[int] = None
    words: int = 0
    paragraphs: int = 0
    table_share: float = 0.0
    creator: str = ""
    last_modified_by: str = ""
    tracked_changes: int = 0
    markdown_marks: int = 0
    italic_words: int = 0
    lexicon_per_1000: float = 0.0
    note: str = ""


@dataclass
class Inventory:
    rows: list[Row] = field(default_factory=list)
    newer_than_cutoff: int = 0

    def write_csv(self, path: str | Path) -> Path:
        """Write the list as CSV. If the file is locked (often open in Excel), save beside it with a timestamp."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._write(path)
        except PermissionError:
            path = path.with_name(f"{path.stem}-{datetime.now():%Y%m%d-%H%M%S}{path.suffix}")
            self._write(path)
        return path

    def _write(self, path: Path) -> None:
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(asdict(Row("", "")).keys()))
            w.writeheader()
            for r in sorted(self.rows, key=lambda r: -r.words):
                w.writerow(asdict(r))


def _pages(path: Path) -> Optional[int]:
    try:
        with zipfile.ZipFile(path) as z:
            m = re.search(r"<Pages>(\d+)</Pages>", z.read("docProps/app.xml").decode("utf-8", "replace"))
        return int(m.group(1)) if m else None
    except (KeyError, zipfile.BadZipFile, OSError):
        return None


def _day(value) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    return str(value)[:10] if value else ""


def inspect_file(path: Path, lexicon) -> Row:
    ext = path.suffix.lower()
    stat = path.stat()
    row = Row(path=str(path), status="ok", ext=ext, file_modified=datetime.fromtimestamp(stat.st_mtime).date().isoformat())
    if ext == ".doc":
        row.status = "legacy-doc"
        row.note = "open in Word and Save As .docx to include"
        return row
    if is_cloud_only(path):
        row.status = "cloud-only"
        row.note = "not downloaded; right-click > Always keep on this device"
        return row
    try:
        parsed = load(path)
    except DocxIntegrityError as exc:
        row.status, row.note = "damaged", str(exc)[:120]
        return row
    except Exception as exc:  # unusual files should be listed, not stop the walk
        row.status, row.note = "damaged", f"{type(exc).__name__}: {str(exc)[:100]}"
        return row

    body = [b for b in parsed.blocks if b.part == "body"]
    row.paragraphs = len(body)
    row.words = sum(b.word_count for b in body)
    table_words = sum(b.word_count for b in body if b.table)
    row.table_share = round(table_words / row.words, 2) if row.words else 0.0
    row.pages = _pages(path)
    props = parsed.document.core_properties
    row.creator, row.last_modified_by = props.author or "", props.last_modified_by or ""
    row.word_created, row.word_saved = _day(props.created), _day(props.modified)
    if row.word_saved and row.file_modified:
        gap = abs((date.fromisoformat(row.word_saved) - date.fromisoformat(row.file_modified)).days)
        row.dates_disagree = gap > 365
    trail = read_doc_trail(path)
    row.tracked_changes = trail.tracked_insertions + trail.tracked_deletions
    text = "\n".join(b.text for b in body if b.text.strip())
    row.markdown_marks = len(_MARKDOWN.findall(text))
    row.italic_words = sum(len(italic_text(parsed, b).split()) for b in body)
    if row.words:
        row.lexicon_per_1000 = round(lexicon_features(text, row.words, lexicon)["total"], 1)
    return row


def effective_date(row: Row) -> str:
    """The date used for the cutoff: the save date stored in the file, else the file system date."""
    return row.word_saved or row.file_modified


def build_inventory(
    root: str | Path,
    before: str = "2024-01-01",
    skips: Iterable[str] = DEFAULT_SKIPS,
    extra_skips: Iterable[str] = (),
    progress=None,
) -> Inventory:
    root = Path(root)
    patterns = [s.lower() for s in list(skips) + list(extra_skips) if s]
    lexicon = load_lexicon()
    inv = Inventory()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not any(p in d.lower() for p in patterns)]
        for name in filenames:
            if name.startswith("~$") or Path(name).suffix.lower() not in (".docx", ".doc"):
                continue
            path = Path(dirpath) / name
            if any(p in name.lower() for p in patterns):
                inv.rows.append(Row(str(path), "skipped", Path(name).suffix.lower(), note="name matches a skip pattern"))
                continue
            row = inspect_file(path, lexicon)
            if effective_date(row) >= before:
                inv.newer_than_cutoff += 1
                continue
            inv.rows.append(row)
            if progress:
                progress(len(inv.rows))
    return inv


def candidates(inv: Inventory, min_words: int = 800, max_table_share: float = 0.5) -> list[Row]:
    """Readable files long enough and prose-like enough to be worth reviewing, longest first."""
    out = [r for r in inv.rows if r.status == "ok" and r.words >= min_words and r.table_share <= max_table_share]
    return sorted(out, key=lambda r: -r.words)
