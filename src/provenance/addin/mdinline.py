"""Inline Markdown: the text a reader sees, and the formatting on it, so new words can be given the same formatting.

Links, bold, italics, code and struck-out words are *spans* over the reader's text. Anything that cannot be moved to
new words safely (an image, a footnote mark, raw HTML, an entity, a template tag) *locks* the text: it is still read
and scored, but never rewritten by the tool.
"""

from __future__ import annotations

import html
import re
from collections import Counter
from dataclasses import dataclass
from typing import Optional

PUNCTUATION = set("""!"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~""")
_AUTOLINK = re.compile(r"<((?:https?://|mailto:)[^\s<>]+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+)>")
_TAG = re.compile(r"<(?:/?[A-Za-z][^<>]*|!--.*?--)>", re.S)
_ENTITY = re.compile(r"&(?:#\d+|#x[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);")
_FOOTNOTE = re.compile(r"\[\^[^\]\s]+\]")
_ATTRIBUTES = re.compile(r"\{:?\s*[.#][^{}]*\}")  # {: .lead }: styling the site applies, not words it posts
_BLOCK_START = re.compile(r"^(?:#{1,6}(?=\s|$)|[-+*](?=\s)|>|\||```|~~~|(?:-{3,}|={3,}|_{3,}|\*{3,})\s*$)")
_NUMBERED_START = re.compile(r"^(\d+)([.)])(?=\s)")


@dataclass(frozen=True)
class Span:
    kind: str  # bold, italic, strike, code, link
    start: int  # offsets into the reader's text
    end: int
    open: str  # the source characters before and after the words
    close: str


@dataclass(frozen=True)
class Inline:
    text: str
    spans: tuple[Span, ...]
    locked: str  # "" or what it holds that stops an automatic rewrite


class _Reader:
    def __init__(self, source: str):
        self.src, self.out, self.spans, self.locked, self.length = source, [], [], "", 0

    def add(self, text: str) -> None:
        self.out.append(text)
        self.length += len(text)

    def lock(self, why: str) -> None:
        self.locked = self.locked or why

    def span(self, kind: str, opening: str, closing: str, read) -> None:
        at, start = len(self.spans), self.length
        self.spans.append(None)  # kept here so that spans list outer first
        read()
        self.spans[at] = Span(kind, start, self.length, opening, closing)

    # -------------------------------------------------------- scanning

    def code_end(self, i: int, end: int) -> Optional[tuple[int, int]]:
        """For a backtick run at ``i``: (run length, where the matching run starts), else None."""
        n = len(self.src[i:end]) - len(self.src[i:end].lstrip("`"))
        for m in re.finditer(r"`+", self.src[i + n:end]):
            if len(m.group()) == n:
                return n, i + n + m.start()
        return None

    def skip(self, i: int, end: int) -> int:
        """The position after the escape or code span starting at ``i``, else ``i + 1``."""
        if self.src[i] == "\\":
            return i + 2
        if self.src[i] == "`":
            found = self.code_end(i, end)
            return found[1] + found[0] if found else i + len(self.src[i:end]) - len(self.src[i:end].lstrip("`"))
        return i + 1

    def closing_bracket(self, i: int, end: int, opening: str, closing: str) -> Optional[int]:
        depth = 0
        while i < end:
            if self.src[i] == opening:
                depth += 1
            elif self.src[i] == closing:
                depth -= 1
                if depth == 0:
                    return i
            i = self.skip(i, end)
        return None

    def link_at(self, i: int, end: int) -> Optional[tuple[int, int]]:
        """For ``[label](url)`` or ``[label][ref]`` at ``i``: (end of the label, end of the whole link)."""
        close = self.closing_bracket(i, end, "[", "]")
        if close is None or close + 1 >= end:
            return None
        nxt = self.src[close + 1]
        if nxt == "(":
            last = self.closing_bracket(close + 1, end, "(", ")")
        elif nxt == "[":
            last = self.closing_bracket(close + 1, end, "[", "]")
        else:
            return None
        return None if last is None else (close, last + 1)

    def closer(self, i: int, end: int, mark: str) -> Optional[int]:
        """Where the emphasis opened by ``mark`` just before ``i`` closes, else None."""
        j = i
        while j < end:
            c = self.src[j]
            if c in "\\`":
                j = self.skip(j, end)
                continue
            if c == "[":
                found = self.link_at(j, end)
                if found:
                    j = found[1]
                    continue
            if c == mark[0]:
                run = j
                while run < end and self.src[run] == c:
                    run += 1
                n = run - j
                if j > i and not self.src[j - 1].isspace() and (c != "_" or run >= end or not self.src[run].isalnum()):
                    if n == len(mark) or (n > len(mark) and len(mark) != 1):
                        return run - len(mark)
                j = run
                continue
            j += 1
        return None

    def read(self, i: int, end: int) -> None:
        src = self.src
        while i < end:
            c = src[i]
            if c == "\\" and i + 1 < end and src[i + 1] in PUNCTUATION:
                self.add(src[i + 1])
                i += 2
            elif c == "`":
                found = self.code_end(i, end)
                if not found:
                    run = len(src[i:end]) - len(src[i:end].lstrip("`"))
                    self.add("`" * run)
                    i += run
                    continue
                n, close = found
                body = src[i + n:close]
                pad = 1 if len(body) > 2 and body[0] == body[-1] == " " and body.strip() else 0
                self.span("code", "`" * n + " " * pad, " " * pad + "`" * n, lambda: self.add(body[pad:len(body) - pad]))
                i = close + n
            elif c == "!" and src.startswith("![", i) and self.link_at(i + 1, end):
                close, last = self.link_at(i + 1, end)
                self.lock("an image")
                self.add(src[i + 2:close])
                i = last
            elif c == "[" and _FOOTNOTE.match(src, i, end):
                self.lock("a footnote mark")
                i = _FOOTNOTE.match(src, i, end).end()
            elif c == "[" and self.link_at(i, end):
                close, last = self.link_at(i, end)
                self.span("link", "[", src[close:last], lambda: self.read(i + 1, close))
                i = last
            elif c == "<" and _AUTOLINK.match(src, i, end):
                m = _AUTOLINK.match(src, i, end)
                self.span("link", "<", ">", lambda: self.add(m.group(1)))
                i = m.end()
            elif c == "<" and _TAG.match(src, i, end):
                self.lock("inline HTML")
                i = _TAG.match(src, i, end).end()
            elif c == "&" and _ENTITY.match(src, i, end):
                m = _ENTITY.match(src, i, end)
                self.lock("an HTML entity")
                self.add(html.unescape(m.group()))
                i = m.end()
            elif c == "{" and src[i:i + 2] in ("{{", "{%"):
                self.lock("a template tag")
                self.add(src[i:i + 2])
                i += 2
            elif c == "{" and _ATTRIBUTES.match(src, i, end):
                self.lock("a style note in braces")
                if self.out and self.out[-1] == " ":
                    self.out.pop()
                    self.length -= 1
                i = _ATTRIBUTES.match(src, i, end).end()
            elif c == "-" and src.startswith("--", i):  # the site posts -- and --- as dashes
                run = len(src[i:end]) - len(src[i:end].lstrip("-"))
                self.add("–" if run == 2 else "—" if run == 3 else "-" * run)
                i += run
            elif c in "*_~":
                i = self.emphasis(i, end)
            else:
                self.add(c)
                i += 1

    def emphasis(self, i: int, end: int) -> int:
        src, c = self.src, self.src[i]
        run = i
        while run < end and src[run] == c:
            run += 1
        n = run - i
        opens = run < end and not src[run].isspace() and (c != "_" or i == 0 or not src[i - 1].isalnum())
        if c == "~":
            n = 2 if n == 2 else 0
        if opens and 1 <= n <= 3:
            mark = c * n
            close = self.closer(run, end, mark)
            if close is not None:
                if n == 3:
                    self.span("bold", c * 2, c * 2, lambda: self.span("italic", c, c, lambda: self.read(run, close)))
                else:
                    kind = "strike" if c == "~" else "bold" if n == 2 else "italic"
                    self.span(kind, mark, mark, lambda: self.read(run, close))
                return close + n
        self.add(src[i:run])
        return run


def posted_dashes(text: str) -> str:
    """-- and --- as the dashes the site posts."""
    return re.sub(r"(?<!-)--(-?)(?!-)", lambda m: "—" if m.group(1) else "–", text)


def parse_inline(source: str) -> Inline:
    reader = _Reader(source)
    reader.read(0, len(source))
    return Inline("".join(reader.out), tuple(reader.spans), reader.locked)


def _whole_words(text: str, words: str) -> list[int]:
    """Where ``words`` appear in ``text`` without being part of a longer word."""
    before = r"(?<!\w)" if words[:1].isalnum() else ""
    after = r"(?!\w)" if words[-1:].isalnum() else ""
    return [m.start() for m in re.finditer(f"(?={before}{re.escape(words)}{after})", text)]


def place_spans(old: Inline, new_text: str) -> Optional[list[Span]]:
    """The old formatting on the same words of ``new_text``: the same occurrence of them, or their only one. None when
    any formatted words are gone (or changed), since the formatting would be lost."""
    placed = []
    for s in old.spans:
        words = old.text[s.start:s.end]
        if not words:
            return None
        now = _whole_words(new_text, words)
        nth = len([i for i in _whole_words(old.text, words) if i < s.start])
        if nth < len(now):
            at = now[nth]
        elif len(now) == 1:
            at = now[0]
        else:
            return None
        placed.append(Span(s.kind, at, at + len(words), s.open, s.close))
    return placed


def _assemble(text: str, spans: list[Span], escape) -> Optional[str]:
    order = sorted(range(len(spans)), key=lambda k: (spans[k].start, -spans[k].end, k))
    out, stack, at = [], [], 0

    def emit(upto: int) -> None:
        nonlocal at
        piece = text[at:upto]
        out.append(piece if any(s.kind == "code" or s.open == "<" for s in stack) else escape(piece))
        at = upto

    for k in order:
        s = spans[k]
        while stack and stack[-1].end <= s.start:
            emit(stack[-1].end)
            out.append(stack.pop().close)
        if stack and s.end > stack[-1].end:
            return None  # two stretches that only partly overlap cannot be written
        emit(s.start)
        out.append(s.open)
        stack.append(s)
    while stack:
        emit(stack[-1].end)
        out.append(stack.pop().close)
    emit(len(text))
    return "".join(out)


def _guard_line_start(source: str) -> str:
    if _NUMBERED_START.match(source):
        return _NUMBERED_START.sub(r"\1\\\2", source)
    return "\\" + source if _BLOCK_START.match(source) else source


def render_inline(text: str, spans: list[Span], escaping: bool = True) -> Optional[str]:
    """``text`` as Markdown with ``spans`` on it, or None if it cannot be written so that it reads back exactly.
    Characters are escaped only where they would otherwise turn into formatting; without ``escaping``, never."""
    wanted = Counter((s.kind, s.start, s.end) for s in spans)
    escapes = (lambda t: t, lambda t: re.sub(r"([\\`*_\[\]])", r"\\\1", t), lambda t: re.sub(r"([\\`*_\[\]~])", r"\\\1", t))
    for escape in escapes if escaping else escapes[:1]:
        out = _assemble(text, spans, escape)
        if out is None:
            return None
        if escaping:
            out = _guard_line_start(out)
        back = parse_inline(out)
        if back.text == text and not back.locked and Counter((s.kind, s.start, s.end) for s in back.spans) == wanted:
            return out
    return None
