"""Split a parsed manuscript into sections and scoring windows.

Rules (every exclusion is counted by reason and listed in the scan report so you can
overrule it):

  * Sections start at each Heading 1 or Heading 2. Titles starting "Part" or "Chapter N"
    are classified as such; everything from "Appendices" on is back matter.
  * Whole sections are skipped when their title marks boilerplate: copyright, ordering
    information, table of contents, notes, indexes, sources. ``include_titles`` and
    ``exclude_titles`` (substring matches) override this.
  * Headings, table-of-contents lines, empty paragraphs, one- or two-word labels and
    quotations (quote style, or a paragraph wrapped in quotation marks) are skipped.
  * Tables: a single-cell table (a callout box) is treated as prose. In a grid, a cell
    paragraph counts only if it has at least ``grid_cell_min_words`` words.
  * Remaining paragraphs are pooled, in order and within one section, into windows of at
    least ``window_words`` words. A short remainder joins the previous window; a section
    with fewer than ``window_words`` words in total gives one window marked
    ``insufficient`` (reported, not scored).
  * With ``table_passages``, the short grid cells skipped above are also pooled, section by
    section and in row order, into a separate list of table windows. A table's first row is
    taken as its header and left out, as are cells with a label's worth of words besides URLs.
    The prose windows are the same with the option on or off.
"""

from __future__ import annotations

import re
import warnings
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Optional

from .docx_io import Block, ParsedDocument

with warnings.catch_warnings():
    warnings.simplefilter("ignore")  # pysbd emits harmless SyntaxWarnings when first imported
    import pysbd

_SEGMENTER = None
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)

DEFAULT_EXCLUDED_SECTIONS: tuple[tuple[str, str], ...] = (
    (r"copyright", "boilerplate"),
    (r"to place orders", "boilerplate"),
    (r"table of contents|^contents$", "toc"),
    (r"^notes$", "notes"),
    (r"\bindex\b", "index"),
    (r"^(sources|references|bibliography|works cited)$", "citations"),
)


@dataclass
class SegmentConfig:
    window_words: int = 150
    min_window_words: int = 0  # a section with at least this many words is scored as one short window (0: window_words)
    grid_cell_min_words: int = 20
    table_passages: bool = False  # also pool short grid cells into separate table windows
    label_max_words: int = 2
    quote_min_words: int = 8
    excluded_sections: tuple[tuple[str, str], ...] = DEFAULT_EXCLUDED_SECTIONS
    exclude_titles: tuple[str, ...] = ()
    include_titles: tuple[str, ...] = ()


@dataclass
class Section:
    index: int
    title: str
    kind: str  # "front", "part", "chapter", "appendix", "other"
    region: str  # "front", "body", "back"
    excluded_reason: Optional[str] = None
    words: int = 0
    scored_words: int = 0
    windows: int = 0


@dataclass
class Window:
    id: int
    section: int
    section_title: str
    block_indexes: list[int]
    paragraphs: list[str]  # normalised paragraph texts
    words: int
    insufficient: bool = False

    @property
    def text(self) -> str:
        return "\n".join(self.paragraphs)


@dataclass
class Segmentation:
    sections: list[Section]
    windows: list[Window]
    excluded: dict[str, dict[str, int]]  # reason -> {"paragraphs": n, "words": w}
    excluded_tables: list[dict]
    total_words: int
    scored_words: int
    table_windows: list[Window] = field(default_factory=list)  # ids follow the prose windows


# ---------------------------------------------------------------- text helpers


def normalise(text: str) -> str:
    """Collapse tabs, non-breaking spaces and runs of spaces; keep line breaks."""
    text = re.sub(r"[ \t   ]+", " ", text)
    return "\n".join(line.strip() for line in text.split("\n")).strip()


def _segmenter():
    global _SEGMENTER
    if _SEGMENTER is None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            _SEGMENTER = pysbd.Segmenter(language="en", clean=False, char_span=True)
    return _SEGMENTER


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """Character spans (start, end) of the sentences of ``text``, whitespace-trimmed."""
    spans = []
    for s in _segmenter().segment(text):
        piece = text[s.start : s.end]
        lead = len(piece) - len(piece.lstrip())
        trail = len(piece) - len(piece.rstrip())
        if piece.strip():
            spans.append((s.start + lead, s.end - trail))
    if not spans and text.strip():
        spans = [(0, len(text))]
    return spans


def text_sentence_spans(text: str) -> list[tuple[int, int]]:
    """Sentence spans of a window's text, splitting each line separately (calibration and scan share this)."""
    spans, offset = [], 0
    for line in text.split("\n"):
        spans += [(offset + s, offset + e) for s, e in sentence_spans(line)] if line.strip() else []
        offset += len(line) + 1
    return spans


def window_sentence_spans(window: Window) -> list[tuple[int, int]]:
    """Sentence spans in ``window.text`` coordinates; paragraphs are split separately."""
    spans, offset = [], 0
    for para in window.paragraphs:
        spans += [(offset + s, offset + e) for s, e in sentence_spans(para)]
        offset += len(para) + 1  # the joining newline
    return spans


# ---------------------------------------------------------------- sectioning


def _title(block: Block) -> str:
    return re.sub(r"\s+", " ", block.text).strip()


def _kind(title: str) -> str:
    if re.match(r"(?i)part\b", title):
        return "part"
    if re.match(r"(?i)chapter\s+\d+", title):
        return "chapter"
    if re.match(r"(?i)appendices|appendix\b", title):
        return "appendix"
    return "other"


def _section_exclusion(title: str, cfg: SegmentConfig) -> Optional[str]:
    low = title.lower()
    if any(t.lower() in low for t in cfg.include_titles):
        return None
    if any(t.lower() in low for t in cfg.exclude_titles):
        return "excluded-by-you"
    for pattern, reason in cfg.excluded_sections:
        if re.search(pattern, low):
            return reason
    return None


def _is_quotation(block: Block, cfg: SegmentConfig) -> bool:
    if block.style_name and re.search(r"quote|block text", block.style_name, re.I):
        return True
    t = block.text.strip()
    return bool(
        block.word_count >= cfg.quote_min_words
        and t[:1] in "\"“"
        and t[-1:] in "\"”"
    )


def pool_into_windows(items: list, words_of, min_words: int, min_single: Optional[int] = None) -> tuple[list[list], bool]:
    """Group consecutive items into windows of at least ``min_words`` words.

    A short remainder joins the previous window. If the items total fewer than ``min_words`` words they
    form one window; the second return value is True ("too short to score") when they also total fewer
    than ``min_single`` words (default: ``min_words``).
    """
    groups: list[list] = []
    cur: list = []
    words = 0
    for item in items:
        cur.append(item)
        words += words_of(item)
        if words >= min_words:
            groups.append(cur)
            cur, words = [], 0
    insufficient = False
    if cur:
        if groups:
            groups[-1].extend(cur)
        else:
            groups.append(cur)
            insufficient = words < (min_single if min_single is not None else min_words)
    return groups, insufficient


def segment(parsed: ParsedDocument, cfg: Optional[SegmentConfig] = None) -> Segmentation:
    cfg = cfg or SegmentConfig()
    body = [b for b in parsed.blocks if b.part == "body"]

    # table shape: a table with exactly one cell is a callout box
    cells: dict[int, set] = defaultdict(set)
    for b in body:
        if b.table:
            cells[b.table.table_index].add((b.table.row, b.table.col))

    sections = [Section(0, "(start of document)", "front", "front")]
    section_of: dict[int, int] = {}
    region = "front"
    for b in body:
        if b.heading_level in (1, 2) and not b.is_toc and b.text.strip():
            title = _title(b)
            kind = _kind(title)
            if kind == "part" and region == "front":
                region = "body"
            if kind == "appendix":
                region = "back"
            sections.append(Section(len(sections), title, kind, region))
        section_of[b.index] = len(sections) - 1
    for s in sections:
        s.excluded_reason = _section_exclusion(s.title, cfg)

    # a table's first row is its header when it has more rows below it
    headers = {t: min(r for r, _ in v) for t, v in cells.items() if len({r for r, _ in v}) > 1}
    table_kept: dict[int, list[Block]] = defaultdict(list)

    excluded: dict[str, Counter] = defaultdict(Counter)
    table_excl: dict[int, dict] = {}
    kept: dict[int, list[Block]] = defaultdict(list)
    total_words = 0

    def skip(reason: str, b: Block) -> None:
        excluded[reason]["paragraphs"] += 1
        excluded[reason]["words"] += b.word_count

    for b in body:
        total_words += b.word_count
        sec = sections[section_of[b.index]]
        sec.words += b.word_count
        if not b.text.strip():
            skip("empty", b)
        elif b.is_toc:
            skip("toc", b)
        elif b.heading_level is not None:
            skip("heading", b)
        elif sec.excluded_reason:
            skip(f"section:{sec.excluded_reason}", b)
        elif _is_quotation(b, cfg):
            skip("quotation", b)
        elif b.word_count <= cfg.label_max_words:
            skip("label", b)
        elif b.table and len(cells[b.table.table_index]) > 1 and b.word_count < cfg.grid_cell_min_words:
            skip("grid-cell-short", b)
            t = table_excl.setdefault(
                b.table.table_index, {"table": b.table.table_index, "first_block": b.index, "paragraphs": 0, "words": 0}
            )
            t["paragraphs"] += 1
            t["words"] += b.word_count
            if (
                cfg.table_passages
                and headers.get(b.table.table_index) != b.table.row
                and len(_URL.sub(" ", b.text).split()) > cfg.label_max_words
            ):
                table_kept[sec.index].append(b)
        else:
            kept[sec.index].append(b)

    def pool(sec: Section, blocks: list[Block], first_id: int) -> list[Window]:
        groups, insufficient = pool_into_windows(blocks, lambda b: b.word_count, cfg.window_words, cfg.min_window_words or None)
        return [
            Window(
                id=first_id + n,
                section=sec.index,
                section_title=sec.title,
                block_indexes=[b.index for b in g],
                paragraphs=[normalise(b.text) for b in g],
                words=sum(b.word_count for b in g),
                insufficient=insufficient,
            )
            for n, g in enumerate(groups)
        ]

    windows: list[Window] = []
    for sec in sections:
        for w in pool(sec, kept.get(sec.index, []), len(windows)):
            windows.append(w)
            sec.windows += 1
            if not w.insufficient:
                sec.scored_words += w.words
    table_windows: list[Window] = []
    for sec in sections:
        table_windows += pool(sec, table_kept.get(sec.index, []), len(windows) + len(table_windows))

    scored = sum(w.words for w in windows if not w.insufficient)
    return Segmentation(
        sections=sections,
        windows=windows,
        excluded={k: dict(v) for k, v in excluded.items()},
        excluded_tables=sorted(table_excl.values(), key=lambda t: -t["words"]),
        total_words=total_words,
        scored_words=scored,
        table_windows=table_windows,
    )
