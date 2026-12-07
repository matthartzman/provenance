"""Calibration text that is NOT yours: stratum E, "other human" writing.

Other people's writing can teach the tool what human prose looks like, and act as a
control (a 2018 management book must not be flagged as AI). It must never feed your
style baseline, which has to be your own voice, and it never proves your own false-flag
rate. Stratum E is therefore stored and tested on its own.

Folder layout (``calibration/other/``)::

    manifest.csv      file,year,source,license[,pages]  (pages is optional, e.g. 15-300, for PDFs)
    chapter1.txt      plain text, Markdown, DOCX or text PDF files named in the manifest

Rules, each one a reason a file is skipped and reported:
  * the file must be listed in the manifest and exist;
  * ``year`` is required and must be 2021 or earlier (later text may contain AI help);
  * ``license`` is required (public domain, CC-BY, "own copy, private use", ...): you
    state the right you have to use it, the tool records it;
  * only .txt, .md and .docx are read, and the text must reach one window (150 words).
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .docx_io import DocxIntegrityError, italic_text, load
from .pdf_io import PdfUnreadable, pdf_paragraphs
from .segment import SegmentConfig, normalise, pool_into_windows, segment

MAX_YEAR = 2021
SUPPORTED = {".txt", ".md", ".docx", ".pdf"}


@dataclass
class Sample:
    stratum: str
    source_id: str
    year: Optional[int]
    text: str
    words: int
    meta: dict = field(default_factory=dict)


@dataclass
class OtherCorpus:
    samples: list[Sample] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (file, reason)
    unlisted: list[str] = field(default_factory=list)  # files in the folder but not in the manifest

    @property
    def words(self) -> int:
        return sum(s.words for s in self.samples)

    def sources(self) -> int:
        return len({s.source_id for s in self.samples})


def _windows_from_text(text: str, window_words: int) -> list[str]:
    paragraphs = [normalise(p) for p in re.split(r"\n\s*\n", text) if len(p.split()) >= 3]
    groups, insufficient = pool_into_windows(paragraphs, lambda p: len(p.split()), window_words)
    return [] if insufficient else ["\n".join(g) for g in groups]


def _windows_from_docx(path: Path, window_words: int) -> list[str]:
    """Windows of prose from a DOCX, pooled across the whole document.

    The segmenter's exclusion rules apply (headings, table of contents, labels, short grid cells),
    but sections are not kept apart: for calibration a short headed section is just more text.
    """
    seg = segment(load(path), SegmentConfig(window_words=window_words))
    paragraphs = [p for w in seg.windows for p in w.paragraphs]
    groups, insufficient = pool_into_windows(paragraphs, lambda p: len(p.split()), window_words)
    return [] if insufficient else ["\n".join(g) for g in groups]


def _windows_from_pdf(path: Path, window_words: int, pages: Optional[str] = None) -> list[str]:
    groups, insufficient = pool_into_windows(pdf_paragraphs(path, pages), lambda p: len(p.split()), window_words)
    return [] if insufficient else ["\n".join(g) for g in groups]


def _paragraphs_from_file(path: Path, pages: Optional[str] = None) -> list[str]:
    """The prose paragraphs of a file, for pooling several short documents into longer windows."""
    suffix = path.suffix.lower()
    if suffix == ".docx":
        seg = segment(load(path), SegmentConfig())
        return [p for w in seg.windows for p in w.paragraphs]
    if suffix == ".pdf":
        return pdf_paragraphs(path, pages)
    text = path.read_text(encoding="utf-8", errors="replace")
    return [normalise(p) for p in re.split(r"\n\s*\n", text) if len(p.split()) >= 3]


def _windows_from_file(path: Path, window_words: int, pages: Optional[str] = None) -> list[str]:
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return _windows_from_docx(path, window_words)
    if suffix == ".pdf":
        return _windows_from_pdf(path, window_words, pages)
    return _windows_from_text(path.read_text(encoding="utf-8", errors="replace"), window_words)


def load_other_corpus(folder: str | Path, max_year: int = MAX_YEAR, window_words: int = 150) -> OtherCorpus:
    folder = Path(folder)
    out = OtherCorpus()
    manifest = folder / "manifest.csv"
    if not manifest.is_file():
        out.skipped.append(("manifest.csv", "manifest.csv not found: add one with columns file,year,source,license"))
        return out
    with open(manifest, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    listed = {(r.get("file") or "").strip() for r in rows}
    out.unlisted = sorted(
        p.name for p in folder.iterdir() if p.is_file() and p.name != "manifest.csv" and p.name not in listed
    )

    for row in rows:
        name = (row.get("file") or "").strip()
        if not name:
            continue
        year_text = (row.get("year") or "").strip()
        license_ = (row.get("license") or "").strip()
        path = folder / name
        if not path.is_file():
            out.skipped.append((name, "file not found"))
        elif path.suffix.lower() not in SUPPORTED:
            out.skipped.append((name, f"unsupported type {path.suffix or '(none)'}; use .txt, .md, .docx or .pdf"))
        elif not year_text.isdigit():
            out.skipped.append((name, "year missing; undated text could contain AI help"))
        elif int(year_text) > max_year:
            out.skipped.append((name, f"year {year_text} is after {max_year}; may contain AI help"))
        elif not license_:
            out.skipped.append((name, "license missing; state the right you have to use this text"))
        else:
            try:
                texts = _windows_from_file(path, window_words, row.get("pages"))
            except (DocxIntegrityError, PdfUnreadable) as exc:
                out.skipped.append((name, f"cannot read: {exc}"))
                continue
            if not texts:
                out.skipped.append((name, f"fewer than {window_words} usable words"))
                continue
            for t in texts:
                out.samples.append(Sample("E", name, int(year_text), t, len(t.split())))
    return out


def load_own_docx(path: str | Path, only: Optional[str] = None, window_words: int = 150, stratum: str = "D") -> list[Sample]:
    """Windows of your own writing from one DOCX (stratum D).

    ``only="italics"`` keeps just the italic text, for files where you wrote the italic
    passages and the rest is someone else's or a template. Runs locally; only derived
    numbers are stored later, never the text.
    """
    if only not in (None, "italics"):
        raise ValueError(f"unknown 'only' option {only!r}; use 'italics' or leave it out")
    path = Path(path)
    if only is None:
        return [Sample(stratum, path.name, None, t, len(t.split())) for t in _windows_from_docx(path, window_words)]
    parsed = load(path)
    paragraphs = []
    for b in parsed.blocks:
        if b.part != "body" or b.heading_level is not None or b.is_toc:
            continue
        t = normalise(italic_text(parsed, b))
        if len(t.split()) >= 3:
            paragraphs.append(t)
    groups, insufficient = pool_into_windows(paragraphs, lambda p: len(p.split()), window_words)
    if insufficient:
        return []
    return [Sample(stratum, path.name, None, "\n".join(g), sum(len(p.split()) for p in g)) for g in groups]


EDIT_LEVELS = ("unedited", "light", "heavy")
POOL_AI_ABOVE = 150  # with longer windows, documents of one generator are pooled (most are shorter than the window)


def load_ai_corpus(folder: str | Path, window_words: int = 150) -> OtherCorpus:
    """AI-written text for the "AI" side of calibration (stratum "AI").

    ``manifest.csv`` columns: ``file,model,edit_level`` where edit_level is ``unedited``,
    ``light`` (a few human edits) or ``heavy``. Files are .txt, .md or .docx.
    """
    folder = Path(folder)
    out = OtherCorpus()
    manifest = folder / "manifest.csv"
    if not manifest.is_file():
        out.skipped.append(("manifest.csv", "manifest.csv not found: columns file,model,edit_level"))
        return out
    with open(manifest, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    pooled: dict[tuple, list[str]] = {}  # long windows: short AI documents are pooled per generator, edit level and register type
    for row in rows:
        name = (row.get("file") or "").strip()
        level = (row.get("edit_level") or "").strip().lower()
        path = folder / name
        if not name:
            continue
        if not path.is_file():
            out.skipped.append((name, "file not found"))
        elif path.suffix.lower() not in SUPPORTED:
            out.skipped.append((name, f"unsupported type {path.suffix or '(none)'}"))
        elif level not in EDIT_LEVELS:
            out.skipped.append((name, f"edit_level must be one of {', '.join(EDIT_LEVELS)}"))
        elif window_words > POOL_AI_ABOVE:
            try:
                paras = _paragraphs_from_file(path, row.get("pages"))
            except (DocxIntegrityError, PdfUnreadable) as exc:
                out.skipped.append((name, f"cannot read: {exc}"))
                continue
            reg = row.get("register", "")
            kind = "email" if "email" in reg.lower() else "formal"
            pooled.setdefault((row.get("model", ""), level, kind), []).append((name, reg, paras))
        else:
            try:
                texts = _windows_from_file(path, window_words, row.get("pages"))
            except (DocxIntegrityError, PdfUnreadable) as exc:
                out.skipped.append((name, f"cannot read: {exc}"))
                continue
            if not texts:
                out.skipped.append((name, f"fewer than {window_words} usable words"))
            for t in texts:
                out.samples.append(Sample("AI", name, None, t, len(t.split()), {"edit_level": level, "model": row.get("model", ""), "register": row.get("register", ""), "files": [name]}))
    for (model, level, kind), docs in pooled.items():
        paragraphs = [(name, p) for name, _, paras in docs for p in paras]  # each paragraph keeps its file's name
        groups, insufficient = pool_into_windows(paragraphs, lambda p: len(p[1].split()), window_words)
        if insufficient:
            out.skipped.append((f"{model} {level} {kind}: {len(docs)} files", f"fewer than {window_words} usable words in total"))
            continue
        reg = docs[0][1] if kind == "email" else ""
        for k, g in enumerate(groups, 1):
            t = "\n".join(p for _, p in g)
            files = list(dict.fromkeys(name for name, _ in g))  # names only: which calibration files a window came from
            out.samples.append(Sample("AI", f"{model}:{level}:{kind}#{k}", None, t, len(t.split()),
                                      {"edit_level": level, "model": model, "register": reg or "formal documents", "files": files}))
    return out
