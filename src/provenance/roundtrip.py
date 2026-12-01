"""Round-trip verification: annotating a manuscript changes nothing but comments and highlights.

This is the Milestone 1 exit check ("manuscript round-trips intact"). It parses the
source, writes an annotated copy with comments on a seeded sample of paragraphs,
and then proves that:

  * the source file was not modified;
  * the parser saw every paragraph (cross-checked by an independent XML count);
  * the copy passes the file-integrity checks and re-parses;
  * paragraph text is identical, paragraph for paragraph;
  * once comment markers and highlights are removed, ``word/document.xml`` is
    identical to the original (canonical XML);
  * every other part is unchanged (media byte for byte, XML canonically), apart
    from the new comments parts;
  * exactly the sampled paragraphs carry a comment.
"""

from __future__ import annotations

import hashlib
import random
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from lxml import etree

from .docx_io import (
    P, R, T, Annotation, W, _in_fallback, _is_hidden, _nearest_para, _w, annotate, load,
)
from .integrity import check_docx

_COMMENT_MARKERS = (_w("commentRangeStart"), _w("commentRangeEnd"))
_LEGIT_NEW_PARTS_PREFIX = "word/comments"


@dataclass
class RoundTripResult:
    ok: bool
    problems: list[str] = field(default_factory=list)
    paragraphs: int = 0
    words: int = 0
    annotated: int = 0
    skipped: int = 0
    seconds: float = 0.0
    output: Optional[Path] = None


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalized_document_xml(path: Path) -> bytes:
    """document.xml with comment markers, comment-reference runs and highlights removed."""
    with zipfile.ZipFile(path) as z:
        root = etree.fromstring(z.read("word/document.xml"))
    for el in list(root.iter(*_COMMENT_MARKERS)):
        el.getparent().remove(el)
    for run in list(root.iter(R)):
        if run.find(_w("commentReference")) is not None:
            run.getparent().remove(run)
    for el in list(root.iter(_w("highlight"))):
        el.getparent().remove(el)
    for rpr in list(root.iter(_w("rPr"))):
        if len(rpr) == 0 and not rpr.attrib:
            rpr.getparent().remove(rpr)
    return etree.tostring(root, method="c14n")


def _independent_counts(path: Path) -> tuple[int, int]:
    """Paragraph and word counts from a plain XML walk, separate from the parser."""
    with zipfile.ZipFile(path) as z:
        root = etree.fromstring(z.read("word/document.xml"))
    paragraphs = words = 0
    for p in root.iter(P):
        if _in_fallback(p):
            continue
        paragraphs += 1
        pieces = []
        for el in p.iter(T, _w("tab"), _w("br"), _w("cr")):
            if _nearest_para(el) is not p:
                continue
            if el.tag == _w("br") and el.get(_w("type")) not in (None, "textWrapping"):
                continue  # page and column breaks separate nothing
            anc, skip = el.getparent(), False
            while anc is not None and anc is not p:
                if anc.tag in (_w("del"), _w("moveFrom")) or (anc.tag == R and _is_hidden(anc)):
                    skip = True
                    break
                anc = anc.getparent()
            if not skip:
                pieces.append(el.text or "" if el.tag == T else " ")  # tabs and line breaks separate words
        words += len("".join(pieces).split())
    return paragraphs, words


def _compare_other_parts(src: Path, out: Path, problems: list[str]) -> None:
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(out) as b:
        a_names, b_names = set(a.namelist()), set(b.namelist())
        for missing in sorted(a_names - b_names):
            problems.append(f"part missing from the copy: {missing}")
        for extra in sorted(b_names - a_names):
            if not extra.startswith(_LEGIT_NEW_PARTS_PREFIX):
                problems.append(f"unexpected new part in the copy: {extra}")
        skip = {"word/document.xml", "[Content_Types].xml", "word/_rels/document.xml.rels"}
        for name in sorted(a_names & b_names - skip):
            da, db = a.read(name), b.read(name)
            if da == db:
                continue
            if name.endswith((".xml", ".rels")):
                try:
                    ca = etree.tostring(etree.fromstring(da), method="c14n")
                    cb = etree.tostring(etree.fromstring(db), method="c14n")
                except etree.XMLSyntaxError:
                    problems.append(f"part changed and is not valid XML: {name}")
                    continue
                if ca == cb:
                    continue
                if name == "word/styles.xml":  # style definitions may be added, never removed
                    ids_a = set(etree.fromstring(da).xpath("//w:style/@w:styleId", namespaces={"w": W}))
                    ids_b = set(etree.fromstring(db).xpath("//w:style/@w:styleId", namespaces={"w": W}))
                    if ids_a <= ids_b:
                        continue
            problems.append(f"part changed: {name}")


def verify_roundtrip(
    source: str | Path,
    sample: int = 20,
    seed: int = 0,
    keep: str | Path | None = None,
) -> RoundTripResult:
    """Run the full round-trip check on ``source``. If ``keep`` is given, the annotated copy is saved there."""
    start = time.perf_counter()
    src = Path(source)
    problems: list[str] = []
    result = RoundTripResult(ok=False)

    report = check_docx(src)
    if not report.ok:
        result.problems = [f"source failed integrity checks: {p}" for p in report.problems]
        return result
    before = _sha256(src)

    parsed = load(src)
    body = [b for b in parsed.blocks if b.part == "body"]
    result.paragraphs = len(body)
    result.words = sum(b.word_count for b in body)
    src_texts = [b.text for b in body]

    raw_paras, raw_words = _independent_counts(src)
    if raw_paras != len(body):
        problems.append(f"parser found {len(body)} paragraphs but an independent count found {raw_paras}")
    if raw_words != result.words:
        problems.append(f"parser counted {result.words} words but an independent count found {raw_words}")

    eligible = [b for b in body if b.word_count >= 1]
    chosen = random.Random(seed).sample(eligible, min(sample, len(eligible)))
    targets = [
        (b, Annotation(comment=f"Provenance round-trip check\nParagraph {b.index}", highlight=True))
        for b in chosen
    ]

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(keep) if keep else Path(tmp) / "roundtrip.reviewed.docx"
        annotated = annotate(parsed, targets, out, overwrite=bool(keep))
        result.annotated, result.skipped = len(annotated.applied), len(annotated.skipped)
        result.output = out if keep else None
        if annotated.skipped:
            problems.append(f"{len(annotated.skipped)} sampled paragraphs could not be annotated")

        out_report = check_docx(out)
        if not out_report.ok:
            problems += [f"copy failed integrity checks: {p}" for p in out_report.problems]
        else:
            out_body = [b for b in load(out).blocks if b.part == "body"]
            if len(out_body) != len(body):
                problems.append(f"copy has {len(out_body)} paragraphs, source has {len(body)}")
            else:
                changed = [i for i, (a, b) in enumerate(zip(src_texts, (x.text for x in out_body))) if a != b]
                if changed:
                    problems.append(f"text differs in {len(changed)} paragraphs (first at index {changed[0]})")
            if _normalized_document_xml(src) != _normalized_document_xml(out):
                problems.append("document.xml differs from the original beyond comments and highlights")
            _compare_other_parts(src, out, problems)

            with zipfile.ZipFile(out) as z:
                doc = etree.fromstring(z.read("word/document.xml"))
                starts = len(doc.findall(f".//{_COMMENT_MARKERS[0]}"))
                n_comments = 0
                if "word/comments.xml" in z.namelist():
                    n_comments = len(etree.fromstring(z.read("word/comments.xml")).findall(_w("comment")))
            if starts != len(annotated.applied) or n_comments != len(annotated.applied):
                problems.append(
                    f"expected {len(annotated.applied)} comments, found {n_comments} comments and {starts} anchors"
                )

    if _sha256(src) != before:
        problems.append("the source file changed during the check")

    result.problems = problems
    result.ok = not problems
    result.seconds = time.perf_counter() - start
    return result
