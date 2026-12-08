"""A Markdown file for the check page: its blocks, the document built from them for the scan, and writing changes back.

Every block remembers which characters of the file hold its words, so a change replaces those and nothing else: the
encoding, byte-order mark, line endings and every other character stay as they were.
"""

from __future__ import annotations

import codecs
import hashlib
import io
import os
import re
import textwrap
import threading
from collections import Counter
from functools import wraps
from pathlib import Path
from typing import Optional

import docx

from ..segment import normalise
from .mdblock import Block, Refused
from .mdinline import Inline, _whole_words, parse_inline, place_spans, posted_dashes, render_inline
from .mdvalues import replace_value, value_blocks

STALE = "This paragraph changed since the scan; Rescan."
UNCLOSED = "The settings block at the top starts with --- but never closes with another --- line."
YAML_SUFFIXES = (".yaml", ".yml")
SKIPPED_PARTS = ("sources", "references", "bibliography", "works cited", "notes")  # a heading that is exactly one of these
CHECKED_KINDS = ("paragraph", "item", "value")

_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"^( {0,3}(#{1,6})[ \t]+)(.*?)(?:[ \t]+#+)?[ \t]*$")
_UNDERLINE = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_RULE = re.compile(r"^ {0,3}([-*_])[ \t]*(?:\1[ \t]*){2,}$")
_QUOTE = re.compile(r"^ {0,3}>[ \t]?")
_ITEM = re.compile(r"^([ \t]*(?:[-+*]|\d{1,9}[.)])[ \t]+(?:\[[ xX]\][ \t]+)?)(?=\S)")
_TABLE_RULE = re.compile(r"^[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")
_DEFINITION = re.compile(r"^ {0,3}\[[^\]]+\]:[ \t]")
_HTML_BLOCK = re.compile(r"^ {0,3}<(?:(!--)|/?(address|article|aside|blockquote|details|dialog|div|dl|fieldset|figcaption|figure|footer|"
                         r"form|h[1-6]|header|hr|iframe|main|nav|ol|p|pre|script|section|style|summary|table|ul|video)\b)", re.I)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _lines(source: str, begin: int = 0) -> list[tuple[int, str]]:
    """(offset, line without its ending) from ``begin`` on."""
    return [(m.start() + begin, m.group().rstrip("\r\n")) for m in re.finditer(r"[^\n]*\n|[^\n]+$", source[begin:])]


def settings_block(source: str) -> tuple[int, int, int]:
    """(start of the settings, their end, where the text begins); all 0 without a settings block."""
    first = re.match(r"---[ \t]*\r?\n", source)
    if not first:
        return 0, 0, 0
    closing = re.compile(r"^---[ \t]*\r?$\n?", re.M).search(source, first.end())
    if not closing:
        raise Refused(UNCLOSED)
    return first.end(), closing.start(), closing.end()


class _Body:
    def __init__(self, source: str, begin: int):
        self.source, self.lines, self.i, self.blocks = source, _lines(source, begin), 0, []
        self.in_list = False

    def line(self, k: int = 0) -> Optional[str]:
        return self.lines[self.i + k][1] if self.i + k < len(self.lines) else None

    def other(self, count: int) -> None:
        rows = self.lines[self.i:self.i + count]
        self.blocks.append(Block("other", "\n".join(text for _, text in rows), start=rows[0][0], end=rows[-1][0] + len(rows[-1][1])))
        self.i += count

    def words(self, kind: str, pieces: list[tuple[int, int]], level: int = 0, locked: str = "") -> None:
        """A block of text from the (start, end) stretches of the file that hold it, one per line."""
        parts = [self.source[a:b] for a, b in pieces]
        if any(p.endswith(("  ", "\\")) for p in parts[:-1]):
            locked = locked or "a forced line break"
        inline = parse_inline(" ".join(p.strip() for p in parts))
        first, last = pieces[0], pieces[-1]
        start = first[0] + len(parts[0]) - len(parts[0].lstrip())
        end = last[0] + len(parts[-1].rstrip())
        self.blocks.append(Block(kind, inline.text, inline.spans, start, end, locked or inline.locked, level=level))

    def interrupts(self, text: str) -> bool:
        return bool(_FENCE.match(text) or _HEADING.match(text) or _QUOTE.match(text) or _HTML_BLOCK.match(text))

    def parse(self) -> list[Block]:
        while self.i < len(self.lines):
            offset, text = self.lines[self.i]
            if not text.strip():
                self.i += 1
                continue
            if not self.start_block(offset, text):
                self.paragraph(offset, text)
        return self.blocks

    def start_block(self, offset: int, text: str) -> bool:
        fence = _FENCE.match(text)
        if fence:
            n = 1
            while self.line(n) is not None and not self.line(n).lstrip().startswith(fence.group(1)):
                n += 1
            self.other(n + (self.line(n) is not None))
            return True
        if text.startswith(("    ", "\t")) and not self.in_list:
            n = 1
            while self.line(n) is not None and (self.line(n).startswith(("    ", "\t")) or not self.line(n).strip()):
                n += 1
            while not self.lines[self.i + n - 1][1].strip():
                n -= 1
            self.other(n)
            return True
        heading = _HEADING.match(text)
        if heading:
            self.in_list = False
            self.words("heading", [(offset + len(heading.group(1)), offset + heading.end(3))], level=len(heading.group(2)))
            self.i += 1
            return True
        if _RULE.match(text) or _DEFINITION.match(text):
            self.other(1)
            return True
        if text.lstrip().startswith("|") or ("|" in text and "|" in (self.line(1) or "") and _TABLE_RULE.match(self.line(1))):
            n = 1
            while (self.line(n) or "").strip():
                n += 1
            self.other(n)
            return True
        if _HTML_BLOCK.match(text):
            self.html_block(_HTML_BLOCK.match(text))
            return True
        if _QUOTE.match(text):
            self.quote()
            return True
        if _ITEM.match(text):
            self.in_list = True
            self.item(offset, text)
            return True
        return False

    def html_block(self, found: re.Match) -> None:
        n = 0
        if found.group(1):  # a comment runs to its closing mark
            while self.line(n) is not None and "-->" not in self.line(n):
                n += 1
            self.other(n + (self.line(n) is not None))
            return
        tag, depth = found.group(2), 0
        while self.line(n) is not None:
            depth += len(re.findall(rf"<{tag}\b", self.line(n), re.I)) - len(re.findall(rf"</{tag}\s*>", self.line(n), re.I))
            n += 1
            if depth <= 0 or (tag.lower() == "hr"):
                break
        self.other(n)

    def quote(self) -> None:
        self.in_list = False
        pieces: list[tuple[int, int]] = []
        while self.line() is not None and self.line().strip():
            offset, text = self.lines[self.i]
            mark = _QUOTE.match(text)
            body = text[mark.end():] if mark else text
            if body.strip():
                pieces.append((offset + len(text) - len(body), offset + len(text)))
            elif pieces:
                self.words("quote", pieces, locked="quoted words")
                pieces = []
            self.i += 1
        if pieces:
            self.words("quote", pieces, locked="quoted words")

    def item(self, offset: int, text: str) -> None:
        pieces = [(offset + _ITEM.match(text).end(), offset + len(text))]
        self.i += 1
        while self.line() is not None and self.line().strip() and not _ITEM.match(self.line()) and not self.interrupts(self.line()):
            at, more = self.lines[self.i]
            pieces.append((at + len(more) - len(more.lstrip()), at + len(more)))
            self.i += 1
        self.words("item", pieces)

    def paragraph(self, offset: int, text: str) -> None:
        continued = self.in_list and text.startswith((" ", "\t"))  # another paragraph of a list item
        self.in_list = continued
        pieces = [(offset + len(text) - len(text.lstrip()), offset + len(text))]
        self.i += 1
        while self.line() is not None and self.line().strip():
            if _UNDERLINE.match(self.line()):
                self.words("heading", pieces, level=1 if self.line().lstrip().startswith("=") else 2)
                self.i += 1
                return
            if self.interrupts(self.line()):
                break
            at, more = self.lines[self.i]
            pieces.append((at + len(more) - len(more.lstrip()), at + len(more)))
            self.i += 1
        self.words("item" if continued else "paragraph", pieces)


def parse_markdown(source: str) -> list[Block]:
    """The blocks of a Markdown text, after any settings block, with ``checked`` set."""
    blocks = _Body(source, settings_block(source)[2]).parse()
    skipping = 0
    for b in blocks:
        if b.kind == "heading":
            if skipping and b.level <= skipping:
                skipping = 0
            if not skipping and b.text.strip().lower().rstrip(":") in SKIPPED_PARTS:
                skipping = b.level
        b.checked = b.kind in CHECKED_KINDS and not skipping and bool(b.text.strip())
    return blocks


def _wrapped(source: str, block: Block, rendered: str) -> Optional[str]:
    """``rendered`` wrapped as the old block was, or None when the old block was on one line."""
    old = source[block.start:block.end]
    if "\n" not in old:
        return None
    line_start = source.rfind("\n", 0, block.start) + 1
    lines = source[line_start:block.end].replace("\r", "").split("\n")
    width = max(len(x) for x in lines)
    indent = lines[1][:len(lines[1]) - len(lines[1].lstrip())]
    first = " " * (block.start - line_start)
    out = textwrap.wrap(rendered, width=width, initial_indent=first, subsequent_indent=indent, break_long_words=False, break_on_hyphens=False)
    eol = "\r\n" if "\r\n" in old else "\n"
    return eol.join(out)[len(first):] if out else rendered


def _signature(b: Block) -> tuple:
    return b.kind, b.text, tuple(sorted((s.kind, s.start, s.end) for s in b.spans))


def _locked(method):
    """The service answers requests side by side: nothing may re-read the file while it is being used."""
    @wraps(method)
    def run(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return run


class MarkdownFile:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.reload()

    # ------------------------------------------------------------ reading

    @_locked
    def reload(self) -> None:
        try:
            data = self.path.read_bytes()
        except OSError as exc:
            raise Refused(f"{self.path.name} could not be read: {exc.strerror or exc}") from exc
        if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            raise Refused(f"{self.path.name} is saved as UTF-16; save it as UTF-8 and open it again.")
        self.version = hashlib.sha1(data).hexdigest()
        self._bom = b"\xef\xbb\xbf" if data.startswith(b"\xef\xbb\xbf") else b""
        try:
            self.source, self._encoding = data[len(self._bom):].decode("utf-8"), "utf-8"
        except UnicodeDecodeError:
            self.source, self._encoding = data.decode("cp1252", errors="replace"), "cp1252"
        self.blocks = self.parse(self.source)

    def parse(self, source: str) -> list[Block]:
        if self.path.suffix.lower() in YAML_SUFFIXES:
            return value_blocks(source, 0, len(source))
        begin, end, _ = settings_block(source)
        return (value_blocks(source, begin, end) if end else []) + parse_markdown(source)

    def _settings(self) -> tuple[int, int]:
        """Where this file's settings are: the whole of a .yaml file."""
        if self.path.suffix.lower() in YAML_SUFFIXES:
            return 0, len(self.source)
        return settings_block(self.source)[:2]

    @property
    def name(self) -> str:
        return self.path.name

    def listed(self) -> list[Block]:
        """The blocks the panel sees as paragraphs, in order."""
        return [b for b in self.blocks if b.kind != "other"]

    def paragraphs(self) -> list[str]:
        return [b.text for b in self.listed()]

    @_locked
    def view(self) -> dict:
        items, index = [], 0
        for b in self.blocks:
            listed = b.kind != "other"
            items.append({"kind": b.kind, "text": b.text, "field": b.field, "checked": b.checked, "index": index if listed else None,
                          "spans": [{"kind": s.kind, "start": s.start, "end": s.end} for s in b.spans]})
            index += listed
        return {"name": self.name, "path": str(self.path), "version": self.version, "items": items, "paragraphs": self.paragraphs()}

    @_locked
    def docx_bytes(self) -> bytes:
        """The reader's text as a Word document, for the scan: headings never split the page into sections, and what is
        not to be scored is styled as a quotation."""
        d = docx.Document()
        d.add_heading("This page", 1)
        for b in self.listed():
            style = "Heading 3" if b.kind == "heading" else None if b.checked else "Quote"
            d.add_paragraph(_CONTROL.sub("", b.text), style=style)
        out = io.BytesIO()
        d.save(out)
        return out.getvalue()

    # ------------------------------------------------------------ writing

    def render(self, block: Block, new_text: str) -> str:
        """The Markdown for ``new_text`` carrying the block's formatting."""
        spans = place_spans(Inline(block.text, block.spans, ""), new_text)
        if spans is None:
            lost = [block.text[s.start:s.end] for s in block.spans if not _whole_words(new_text, block.text[s.start:s.end])]
            words = ", ".join(f'"{w}"' for w in lost) or "repeated words"
            raise Refused(f"This rewrite changes words that carry a link or formatting ({words}), so it was not used.")
        # a settings value is not always passed through Markdown by the site, so no escape is ever added to one
        rendered = render_inline(new_text, spans, escaping=block.kind != "value")
        if rendered is None:
            raise Refused("This rewrite cannot be written as Markdown without changing the formatting, so it was not used.")
        old = self.source[block.start:block.end]
        for dash, typed in (("—", "---"), ("–", "--")):  # a dash typed as hyphens stays typed that way
            if dash not in old and re.search(rf"(?<!-){typed}(?!-)", old):
                rendered = rendered.replace(dash, typed)
        return rendered

    @_locked
    def changed(self, index: int, new_text: str) -> str:
        """The whole file with the paragraph at ``index`` replaced; nothing is saved."""
        block = self.listed()[index]
        if block.locked:
            raise Refused(f"This paragraph holds {block.locked}, so it is not changed automatically: edit it in your editor.")
        new_text = re.sub(r"[ \t\r\n\v\f]+", " ", new_text).strip()
        if not new_text:
            raise Refused("An empty paragraph is not written.")
        if not any(s.kind == "code" for s in block.spans):  # inside code, hyphens are hyphens
            new_text = posted_dashes(new_text)
        rendered = self.render(block, new_text)
        if block.kind == "value":  # reads the settings back itself: only this value may differ
            return replace_value(self.source, *self._settings(), block, rendered)
        for piece in (_wrapped(self.source, block, rendered), rendered):
            if piece is not None:
                source = self.source[:block.start] + piece + self.source[block.end:]
                if self._only_changed(source, index, new_text):
                    return source
        raise Refused("This change could not be written without disturbing the rest of the file, so it was not made.")

    def _only_changed(self, source: str, index: int, new_text: str) -> bool:
        """The new file reads as the old one with this one paragraph's words changed."""
        old, new = self.listed(), [b for b in self.parse(source) if b.kind != "other"]
        if len(old) != len(new):
            return False
        for k, (a, b) in enumerate(zip(old, new)):
            if k != index and _signature(a) != _signature(b):
                return False
        a, b = old[index], new[index]
        kinds = Counter(s.kind for s in a.spans) == Counter(s.kind for s in b.spans)
        return a.kind == b.kind and b.text == new_text and kinds

    @_locked
    def preview(self, old_text: str, new_text: str) -> None:
        """Raise ``Refused`` if the paragraph reading ``old_text`` could not be changed to ``new_text``."""
        self.reload()
        want = normalise(old_text)
        index = next((k for k, b in enumerate(self.listed()) if normalise(b.text) == want), None)
        if index is None:
            raise Refused(STALE)
        self.changed(index, new_text)

    @_locked
    def write(self, index: int, expect: str, new_text: str) -> bytes:
        """Change one paragraph on disk and return the file's bytes from before. The file is read again first, so an
        edit made elsewhere is never written over."""
        self.reload()
        listed = self.listed()
        if not 0 <= index < len(listed) or normalise(listed[index].text) != normalise(expect):
            raise Refused(STALE)
        source = self.changed(index, new_text)
        before = self.path.read_bytes()
        try:
            data = self._bom + source.encode(self._encoding)
        except UnicodeEncodeError as exc:
            raise Refused(f"This file's encoding cannot hold the character {source[exc.start]!r}, so the change was not made.") from exc
        self.save(data)
        return before

    @_locked
    def save(self, data: bytes) -> None:
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        try:
            if not os.access(self.path, os.W_OK):
                raise PermissionError(13, "the file is read-only")
            tmp.write_bytes(data)
            os.replace(tmp, self.path)
        except OSError as exc:
            raise Refused(f"{self.name} could not be saved ({exc.strerror or exc}); nothing was changed.") from exc
        finally:
            tmp.unlink(missing_ok=True)
        self.reload()
