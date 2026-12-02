"""Read prose out of a text PDF (reports, textbooks) for the "other people's writing" folder.

PDF text arrives as lines, not paragraphs, with page furniture mixed in. This module:
  * drops running headers and footers (the same line near the top or bottom of many pages)
    and page numbers;
  * joins words split by a hyphen at a line end;
  * rebuilds paragraphs from wrapped lines;
  * drops what is not prose: headings and labels, lines with web addresses, number-heavy
    table or reference lines, and all-capital lines.
A PDF that is only a scan (images of pages) has no text to read; it needs OCR first.
``pages`` can limit the read to a range such as "15-300", to skip front and back matter.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Optional

import logging

from pypdf import PdfReader
from pypdf.errors import PyPdfError

try:  # pypdf 7+ caps the work spent on one page; large textbooks exceed the default
    from pypdf import overwrite_configuration
except ImportError:  # older pypdf has no such cap
    overwrite_configuration = None

# pypdf logs one warning per font about missing fontTools; harmless for plain text, and it floods the console
logging.getLogger("pypdf").setLevel(logging.ERROR)


class PdfUnreadable(ValueError):
    """The PDF cannot be read as text (scanned, protected or damaged)."""


_PAGE_NUMBER = re.compile(r"^(?:page\s+)?(?:\d{1,4}|[ivxlcdm]{1,7})(?:\s+of\s+\d{1,4})?$", re.I)
_LIST_START = re.compile(r"^(?:[•▪●◦\-–]\s+|\(?\d{1,2}[.)]\s+|\([a-z]\)\s+)")
_TERMINAL = re.compile(r"[.?!:;\"”)’]$")


def parse_pages(spec: Optional[str], total: int) -> range:
    """'15-300' (1-based, inclusive) to a range of page indexes; blank means every page."""
    if not spec or not str(spec).strip():
        return range(total)
    m = re.fullmatch(r"\s*(\d*)\s*-\s*(\d*)\s*", str(spec))
    if not m:
        raise PdfUnreadable(f"pages must look like 15-300, not {spec!r}")
    lo = int(m.group(1)) if m.group(1) else 1
    hi = int(m.group(2)) if m.group(2) else total
    return range(max(lo, 1) - 1, min(hi, total))


def _shape(line: str) -> str:
    return re.sub(r"\d+", "#", line.lower())


def _not_prose(line: str) -> bool:
    """A web address, a number-heavy table or reference line, an all-capital heading, or a short unpunctuated heading."""
    low = line.lower()
    if "http" in low or "www." in low:
        return True
    if len(line) >= 6 and sum(c.isdigit() for c in line) > 0.2 * len(line):
        return True
    letters = [c for c in line if c.isalpha()]
    if len(letters) >= 3 and sum(c.isupper() for c in letters) > 0.6 * len(letters):
        return True
    return len(line.split()) <= 6 and not _TERMINAL.search(line)


_YEAR = re.compile(r"\b(?:1[89]|20)\d\d[a-z]?\b")
_BULLET = re.compile(r"[•▪●◦]")


def _list_or_reference(par: str) -> bool:
    """Bulleted checklists and bibliography entries are not prose; they would look like AI formatting."""
    if _BULLET.match(par) or len(_BULLET.findall(par)) >= 2 or par.startswith(("———", "—— ", "__")):
        return True
    words = len(par.split())
    if len(_YEAR.findall(par)) >= max(2, words // 40):
        return True
    return par.count("?") >= 3 and _LIST_START.match(par) is not None


def _could_be_furniture(line: str) -> bool:
    """Running headers and footers are short; a long line is body text even if it repeats."""
    return len(line) <= 70 and len(line.split()) <= 10


def _page_lines(page) -> list[str]:
    """One page's lines; a page that cannot be read is skipped, not fatal for the whole file."""
    try:
        return [ln.strip() for ln in (page.extract_text() or "").splitlines()]
    except Exception:  # noqa: BLE001  pypdf raises many types for odd pages
        return []


def _extract_paragraphs(path: str | Path, pages: Optional[str] = None) -> list[str]:
    if overwrite_configuration is not None:
        try:
            overwrite_configuration(stream_parsing_work_maximum_count=50_000_000)
        except Exception:  # noqa: BLE001
            pass
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted and not reader.decrypt(""):
            raise PdfUnreadable("password-protected")
        selected = parse_pages(pages, len(reader.pages))
        page_lines = [_page_lines(reader.pages[i]) for i in selected]
    except PdfUnreadable:
        raise
    except (PyPdfError, ValueError, KeyError, OSError) as exc:
        raise PdfUnreadable(f"damaged or unsupported PDF: {exc}") from exc

    # running headers and footers: the same shape of line near the top or bottom of many pages
    edge = Counter()
    for lines in page_lines:
        body = [ln for ln in lines if ln]
        for ln in set(body[:3] + body[-3:]):
            if _could_be_furniture(ln):
                edge[_shape(ln)] += 1
    common = {k for k, v in edge.items() if v >= max(3, 0.3 * len(page_lines))}

    stream: list[str] = []
    for lines in page_lines:
        body = [ln for ln in lines if ln]
        edges = set(body[:3] + body[-3:])
        for ln in lines:
            if ln and ln in edges and _could_be_furniture(ln) and (_shape(ln) in common or _PAGE_NUMBER.match(ln)):
                continue
            if _PAGE_NUMBER.match(ln):
                continue
            stream.append(ln)
    if sum(len(ln) for ln in stream) < 200:
        raise PdfUnreadable("no extractable text (a scanned PDF needs OCR first)")

    long_lines = sorted(len(ln) for ln in stream if len(ln) >= 25)
    typical = long_lines[len(long_lines) // 2] if long_lines else 60

    paragraphs, buf = [], ""

    def flush() -> None:
        nonlocal buf
        if buf.strip():
            paragraphs.append(buf.strip())
        buf = ""

    for ln in stream:
        if not ln:
            flush()
            continue
        if _not_prose(ln):
            flush()  # such a line also ends the paragraph before it, and is never glued onto the next one
            continue
        if buf and _LIST_START.match(ln):
            flush()
        if buf.endswith("-") and ln[:1].islower():
            buf = buf[:-1] + ln  # a word split across two lines
        else:
            buf = f"{buf} {ln}" if buf else ln
        if len(ln) < 0.6 * typical and _TERMINAL.search(ln):
            flush()  # a short last line of a paragraph
    flush()

    cleaned = (re.sub(r"\s+", " ", p) for p in paragraphs)
    return [p for p in cleaned if len(p.split()) >= 6 and not _list_or_reference(p)]


CACHE_VERSION = 1  # bump when the extraction or filtering rules change


def pdf_paragraphs(path: str | Path, pages: Optional[str] = None) -> list[str]:
    """Paragraphs of prose from a PDF. pypdf is slow on large files, so the result is cached beside the PDF."""
    import hashlib
    import json

    path = Path(path)
    try:
        st = path.stat()
        key = hashlib.sha1(f"{CACHE_VERSION}|{path.resolve()}|{st.st_size}|{st.st_mtime_ns}|{pages or ''}".encode()).hexdigest()[:20]
        cache = path.parent / ".pdf_text_cache" / f"{path.stem[:40]}-{key}.json"
    except OSError:
        return _extract_paragraphs(path, pages)
    try:
        return json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    paragraphs = _extract_paragraphs(path, pages)
    try:
        cache.parent.mkdir(exist_ok=True)
        cache.write_text(json.dumps(paragraphs), encoding="utf-8")
    except OSError:
        pass  # a read-only folder just means no cache
    return paragraphs
