"""DOCX reading and annotation.

``load`` turns a manuscript into an ordered list of :class:`Block` objects: every
paragraph in body order, including paragraphs inside tables (nested too), text
boxes, footnotes and endnotes. Each block keeps its Word paragraph ID
(``w14:paraId``) and a reference to its XML element, so a comment can later be
anchored to exactly the paragraph it describes.

``annotate`` writes a *copy* with Word comments and yellow highlights. It never
writes over the source file. Body, table and text-box paragraphs can be
annotated; footnote and endnote paragraphs are parsed but skipped when
annotating (the manuscript has none, and the report says so).

Text rules, chosen so scores describe what a reader sees:
  * inserted text (``w:ins``) counts; deleted text (``w:del``) and moved-away
    text (``w:moveFrom``) do not;
  * hidden runs (``w:vanish``) are skipped;
  * field codes are skipped, field results are kept;
  * footnote/comment reference marks, drawings and pictures add no text;
  * tabs become ``\\t`` and soft line breaks ``\\n``; page and column breaks add nothing.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional, Sequence

import docx
from docx.document import Document as DocxDocument
from docx.enum.text import WD_COLOR_INDEX
from docx.text.paragraph import Paragraph
from docx.text.run import Run
from lxml import etree

from .integrity import check_docx

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14 = "http://schemas.microsoft.com/office/word/2010/wordml"
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"


def _w(local: str) -> str:
    return f"{{{W}}}{local}"


P, R, T, TBL, TR, TC = _w("p"), _w("r"), _w("t"), _w("tbl"), _w("tr"), _w("tc")
TAB, BR, CR, NOBREAK = _w("tab"), _w("br"), _w("cr"), _w("noBreakHyphen")
RPR, PPR, PSTYLE, OUTLINE = _w("rPr"), _w("pPr"), _w("pStyle"), _w("outlineLvl")
SDT, SDTCONTENT, VANISH, VAL, TYPE = _w("sdt"), _w("sdtContent"), _w("vanish"), _w("val"), _w("type")
TXBX = _w("txbxContent")
PARA_ID = f"{{{W14}}}paraId"
MC_ALT = f"{{{MC}}}AlternateContent"
MC_FALLBACK = f"{{{MC}}}Fallback"

# Elements whose subtree never contributes visible text to the paragraph itself.
_SKIP_IN_TEXT = {
    RPR, PPR, _w("del"), _w("moveFrom"), _w("delText"), _w("instrText"), TXBX,
    _w("footnoteReference"), _w("endnoteReference"), _w("commentReference"),
    _w("drawing"), _w("pict"), _w("object"), MC_ALT,
}


MAX_HEADING_WORDS = 30  # longer than this and a heading-styled paragraph is treated as prose


class DocxIntegrityError(ValueError):
    """Raised when a file fails the integrity checks and so is not parsed."""


@dataclass(frozen=True)
class TableCell:
    table_index: int  # document order, outer tables before the tables nested in them
    row: int
    col: int  # position among the row's cells (not adjusted for merged cells)
    depth: int  # 0 for a top-level table


@dataclass(eq=False)
class Block:
    index: int  # position within its part, in document order
    part: str  # "body", "footnotes" or "endnotes"
    kind: str  # "body", "table", "textbox", "footnote", "endnote"
    para_id: Optional[str]
    text: str
    style_id: Optional[str]
    style_name: Optional[str]
    heading_level: Optional[int]
    is_toc: bool
    table: Optional[TableCell]
    note_id: Optional[str] = None
    element: etree._Element = field(default=None, repr=False)  # type: ignore[assignment]

    @property
    def word_count(self) -> int:
        return len(self.text.split())

    @property
    def anchor(self) -> str:
        """A stable reference: the Word paragraph ID, else part and position."""
        return self.para_id or f"{self.part}:{self.index}"


@dataclass(eq=False)
class ParsedDocument:
    path: Path
    document: DocxDocument = field(repr=False)
    blocks: list[Block]
    header_footer_parts: list[str]
    italic_styles: set[str] = field(default_factory=set)  # style ids whose font is italic

    def by_anchor(self) -> dict[str, Block]:
        return {b.anchor: b for b in self.blocks}

    def headings(self) -> list[Block]:
        return [b for b in self.blocks if b.heading_level is not None and b.text.strip()]

    def stats(self) -> dict:
        kinds: dict[str, dict[str, int]] = {}
        styles: dict[str, int] = {}
        for b in self.blocks:
            k = kinds.setdefault(b.kind, {"paragraphs": 0, "words": 0})
            k["paragraphs"] += 1
            k["words"] += b.word_count
            styles[b.style_name or "(none)"] = styles.get(b.style_name or "(none)", 0) + 1
        tables = {b.table.table_index for b in self.blocks if b.table}
        nonempty = sorted(b.word_count for b in self.blocks if b.text.strip())
        return {
            "by_kind": kinds,
            "paragraphs": len(self.blocks),
            "words": sum(b.word_count for b in self.blocks),
            "empty_paragraphs": sum(1 for b in self.blocks if not b.text.strip()),
            "tables": len(tables),
            "headings": len(self.headings()),
            "toc_paragraphs": sum(1 for b in self.blocks if b.is_toc),
            "with_paragraph_id": sum(1 for b in self.blocks if b.para_id),
            "header_footer_parts": len(self.header_footer_parts),
            "styles": dict(sorted(styles.items(), key=lambda kv: -kv[1])),
            "longest_paragraph_words": nonempty[-1] if nonempty else 0,
            "median_paragraph_words": nonempty[len(nonempty) // 2] if nonempty else 0,
        }


@dataclass
class Annotation:
    comment: Optional[str]  # None: highlight only, no comment
    highlight: bool = True
    author: str = "Provenance"
    initials: str = "PV"


@dataclass
class AnnotateResult:
    output: Path
    applied: list[int] = field(default_factory=list)  # Block.index values (body part)
    skipped: list[tuple[int, str]] = field(default_factory=list)  # (Block.index, reason)


# ---------------------------------------------------------------- text extraction


def _is_hidden(run: etree._Element) -> bool:
    rpr = run.find(RPR)
    if rpr is None:
        return False
    vanish = rpr.find(VANISH)
    return vanish is not None and vanish.get(VAL) not in ("0", "false", "off")


def paragraph_text(p: etree._Element) -> str:
    """Visible text of one paragraph element (see the module docstring for the rules)."""
    parts: list[str] = []

    def walk(node: etree._Element) -> None:
        for ch in node:
            tag = ch.tag
            if not isinstance(tag, str):  # comments and processing instructions
                continue
            if tag == T:
                parts.append(ch.text or "")
            elif tag == TAB:
                parts.append("\t")
            elif tag in (BR, CR):
                if ch.get(TYPE) in (None, "textWrapping"):
                    parts.append("\n")
            elif tag == NOBREAK:
                parts.append("‑")
            elif tag in _SKIP_IN_TEXT:
                continue
            elif tag == R and _is_hidden(ch):
                continue
            else:
                walk(ch)

    walk(p)
    return "".join(parts)


# ---------------------------------------------------------------- traversal


def _nearest_para(el: etree._Element) -> Optional[etree._Element]:
    node = el.getparent()
    while node is not None and node.tag != P:
        node = node.getparent()
    return node


def _in_fallback(el: etree._Element) -> bool:
    node = el.getparent()
    while node is not None:
        if node.tag == MC_FALLBACK:
            return True
        node = node.getparent()
    return False


class _Walker:
    def __init__(self, part: str, kind: str, style_names: dict[str, str], note_id: Optional[str] = None):
        self.part, self.kind, self.style_names, self.note_id = part, kind, style_names, note_id
        self.blocks: list[Block] = []
        self.table_counter = 0

    def run(self, container: etree._Element, base_index: int = 0) -> None:
        self._walk(container, None, self.kind)

    def _walk(self, container: etree._Element, cell: Optional[TableCell], kind: str) -> None:
        for ch in container:
            tag = ch.tag
            if not isinstance(tag, str):
                continue
            if tag == P:
                self._paragraph(ch, cell, kind)
            elif tag == TBL:
                self._table(ch, cell)
            elif tag == SDT:
                content = ch.find(SDTCONTENT)
                if content is not None:
                    self._walk(content, cell, kind)

    def _table(self, tbl: etree._Element, outer: Optional[TableCell]) -> None:
        index = self.table_counter
        self.table_counter += 1
        depth = 0 if outer is None else outer.depth + 1
        for r, tr in enumerate(tbl.findall(TR)):
            for c, tc in enumerate(tr.findall(TC)):
                self._walk(tc, TableCell(index, r, c, depth), "table" if self.kind == "body" else self.kind)

    def _paragraph(self, p: etree._Element, cell: Optional[TableCell], kind: str) -> None:
        ppr = p.find(PPR)
        style_id = None
        outline = None
        if ppr is not None:
            ps = ppr.find(PSTYLE)
            style_id = ps.get(VAL) if ps is not None else None
            ol = ppr.find(OUTLINE)
            if ol is not None and ol.get(VAL, "").isdigit():
                outline = int(ol.get(VAL)) + 1
        style_name = self.style_names.get(style_id) if style_id else None
        level = outline
        if style_name:
            m = re.fullmatch(r"[Hh]eading (\d)", style_name)
            if m:
                level = int(m.group(1))
        text = paragraph_text(p)
        if level is not None and len(text.split()) > MAX_HEADING_WORDS:
            level = None  # Word often gives pasted prose the heading's style; a paragraph this long is body text
        self.blocks.append(
            Block(
                index=len(self.blocks),
                part=self.part,
                kind=kind,
                para_id=p.get(PARA_ID),
                text=text,
                style_id=style_id,
                style_name=style_name,
                heading_level=level,
                is_toc=bool(style_name and style_name.lower().startswith("toc ")),
                table=cell,
                note_id=self.note_id,
                element=p,
            )
        )
        # Text boxes: their paragraphs are separate blocks. Take the live branch of
        # mc:AlternateContent only, and only boxes that belong to this paragraph.
        for tb in p.iter(TXBX):
            if _in_fallback(tb) or _nearest_para(tb) is not p:
                continue
            self._walk(tb, None, "textbox")


def _style_names(document: DocxDocument) -> dict[str, str]:
    return {s.style_id: s.name for s in document.styles if s.style_id and s.name}


def _note_blocks(document: DocxDocument, partname: str, tag: str, part: str, kind: str, names: dict[str, str]) -> list[Block]:
    blocks: list[Block] = []
    for pkg_part in document.part.package.iter_parts():
        if str(pkg_part.partname) != partname:
            continue
        root = etree.fromstring(pkg_part.blob)
        for note in root.findall(_w(tag)):
            if note.get(_w("type")) in ("separator", "continuationSeparator", "continuationNotice"):
                continue
            walker = _Walker(part, kind, names, note_id=note.get(_w("id")))
            walker._walk(note, None, kind)
            for b in walker.blocks:
                b.index = len(blocks)
                blocks.append(b)
    return blocks


def load(path: str | Path, expected_size: Optional[int] = None) -> ParsedDocument:
    """Parse a DOCX. Refuses files that fail the integrity checks."""
    path = Path(path)
    report = check_docx(path, expected_size)
    if not report.ok:
        raise DocxIntegrityError("; ".join(report.problems))
    document = docx.Document(str(path))
    names = _style_names(document)
    walker = _Walker("body", "body", names)
    walker.run(document.element.body)
    blocks = walker.blocks
    blocks += _note_blocks(document, "/word/footnotes.xml", "footnote", "footnotes", "footnote", names)
    blocks += _note_blocks(document, "/word/endnotes.xml", "endnote", "endnotes", "endnote", names)
    with zipfile.ZipFile(path) as z:
        hf = sorted(n for n in z.namelist() if re.fullmatch(r"word/(header|footer)\d*\.xml", n))
    italic = set()
    for st in document.styles:
        font = getattr(st, "font", None)
        if st.style_id and font is not None and font.italic:
            italic.add(st.style_id)
    return ParsedDocument(path=path, document=document, blocks=blocks, header_footer_parts=hf, italic_styles=italic)


# ---------------------------------------------------------------- italics

_I, _RSTYLE = _w("i"), _w("rStyle")


def _run_is_italic(run: etree._Element, paragraph_style: Optional[str], italic_styles: set[str]) -> bool:
    """Italic by direct formatting, by a character style, or inherited from the paragraph style."""
    rpr = run.find(RPR)
    if rpr is not None:
        direct = rpr.find(_I)
        if direct is not None:
            return direct.get(VAL) not in ("0", "false", "off")
        rs = rpr.find(_RSTYLE)
        if rs is not None and rs.get(VAL) in italic_styles:
            return True
    return paragraph_style in italic_styles


def italic_text(parsed: ParsedDocument, block: Block) -> str:
    """Only the italic text of a paragraph; separate italic stretches are joined with a space."""
    pieces, current = [], []
    for run in block.element.iter(R):
        if _nearest_para(run) is not block.element or _in_fallback(run) or _is_hidden(run):
            continue
        text = "".join(t.text or "" for t in run.findall(T))
        if not text:
            continue
        if _run_is_italic(run, block.style_id, parsed.italic_styles):
            current.append(text)
        elif text.strip() and current:
            pieces.append("".join(current))
            current = []
        elif not text.strip() and current:
            current.append(text)  # a space between two italic runs stays inside the stretch
    if current:
        pieces.append("".join(current))
    return " ".join(p.strip() for p in pieces if p.strip())


# ---------------------------------------------------------------- annotation


def _text_runs(p: etree._Element) -> list[etree._Element]:
    """Runs of this paragraph (including those inside hyperlinks) that carry visible text."""
    runs = []
    for r in p.iter(R):
        if _nearest_para(r) is not p or _in_fallback(r) or _is_hidden(r):
            continue
        anc = r.getparent()
        deleted = False
        while anc is not None and anc is not p:
            if anc.tag in (_w("del"), _w("moveFrom")):
                deleted = True
                break
            anc = anc.getparent()
        if not deleted and r.find(T) is not None:
            runs.append(r)
    return runs


def annotate(
    parsed: ParsedDocument,
    targets: Sequence[tuple[Block, Annotation]],
    out_path: str | Path,
    overwrite: bool = False,
) -> AnnotateResult:
    """Save a copy of the document with comments and highlights on the target blocks.

    The source file is never modified. ``parsed`` is consumed: it holds the edited
    in-memory document afterwards, so load it again before parsing the output.
    """
    out = Path(out_path)
    if out.resolve() == parsed.path.resolve():
        raise ValueError("refusing to overwrite the source manuscript")
    if out.exists() and not overwrite:
        raise FileExistsError(f"{out} already exists")

    result = AnnotateResult(output=out)
    doc = parsed.document
    for block, ann in targets:
        if block.part != "body":
            result.skipped.append((block.index, f"{block.part} paragraphs cannot be annotated yet"))
            continue
        runs = _text_runs(block.element)
        if not runs:
            result.skipped.append((block.index, "no visible text to anchor to"))
            continue
        paragraph = Paragraph(block.element, doc._body)
        wrapped = [Run(r, paragraph) for r in runs]
        if ann.highlight:
            for run in wrapped:
                run.font.highlight_color = WD_COLOR_INDEX.YELLOW
        if ann.comment:
            doc.add_comment(
                runs=[wrapped[0], wrapped[-1]], text=ann.comment, author=ann.author, initials=ann.initials
            )
        result.applied.append(block.index)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    return result
