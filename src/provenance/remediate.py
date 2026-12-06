"""Milestone 4: Word comments with fix options, the ledger, the re-scan and the HTML report.

Everything here is local and needs no API key. A flagged window gets one Word comment on its first
paragraph (and a highlight on all of its paragraphs). The comment gives the score, the reasons and
fix options written from templates. The ledger (a JSON file of hashes, scores and statuses, never
manuscript text) remembers each flag, so a later ``rescan`` can re-score only the paragraphs you edited
and read your replies ("KEEP" or "AI-ASSISTED") in the Word comment threads.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional, Sequence

from . import __version__
from .docx_io import Annotation, W, _w, annotate, load
from .segment import text_sentence_spans

LEDGER_VERSION = 1
AUTHOR = "Provenance"
OPEN_STATES = ("open", "still_flagged")
RECHECK_STATES = OPEN_STATES + ("removed",)  # a removed flag is looked for again (the passage may have been restored)
STATE_TEXT = {
    "open": "open",
    "still_flagged": "still flagged after your edit",
    "resolved": "resolved by your edit",
    "kept": "kept: you say it is your own writing",
    "disclosed": "disclosed as AI-assisted",
    "removed": "comment or paragraph removed",
    "replaced": "replaced with a suggested rewrite",
    "superseded": "found again as part of a later passage",
}
_KEEP = re.compile(r"\bkeep\b", re.I)
_DISCLOSE = re.compile(r"\bai[- ]assisted\b", re.I)


def text_hash(texts: Sequence[str]) -> str:
    """A short fingerprint of paragraph text, so an edit can be noticed without storing the text."""
    norm = "\n".join(" ".join(t.split()) for t in texts)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- comment text


def analyze_passage(texts: Sequence[str], lexicon=None) -> dict:
    """Concrete facts about one flagged passage, so the advice can quote it instead of speaking in general."""
    text = "\n".join(texts)
    sentences = [text[a:b].strip() for a, b in text_sentence_spans(text)]
    sentences = [x for x in sentences if x]
    lens = [len(x.split()) for x in sentences]
    out: dict = {"sentences": len(sentences)}
    if lens:
        mean = sum(lens) / len(lens)
        sd = (sum((n - mean) ** 2 for n in lens) / len(lens)) ** 0.5
        out.update(mean_len=mean, sd_len=sd, min_len=min(lens), max_len=max(lens))
        longest = sentences[lens.index(max(lens))]
        out["longest_start"] = " ".join(longest.split()[:8])
        openers: dict[str, int] = {}
        for x in sentences:
            w = re.sub(r"[^\w']", "", x.split()[0].lower()) if x.split() else ""
            if w:
                openers[w] = openers.get(w, 0) + 1
        top = max(openers.items(), key=lambda kv: kv[1]) if openers else None
        if top and top[1] >= 3 and top[1] >= 0.25 * len(sentences):
            out["repeated_opener"] = top
    phrases: list[str] = []
    contrast = triplet = None
    if lexicon is not None:
        for rx in lexicon.phrases.values():
            for m in rx.finditer(text):
                ph = m.group(0).lower()
                if ph not in phrases:
                    phrases.append(ph)
        rx = lexicon.structures.get("opener_transition")
        if rx is not None:
            for m in rx.finditer(text):
                ph = m.group(0).strip().rstrip(",").lower()
                if ph and ph not in phrases:
                    phrases.append(ph)
        rx = lexicon.structures.get("contrast_frame")
        m = rx.search(text) if rx is not None else None
        contrast = " ".join(text[m.start() : m.start() + 70].split()) if m else None
        rx = lexicon.structures.get("triplet_series")
        hits = [" ".join(m.group(0).split()) for m in rx.finditer(text)] if rx is not None else []
        triplet = (hits[0], len(hits)) if len(hits) >= 2 else None
    out["phrases"] = phrases[:4]
    out["contrast"] = contrast
    out["triplet"] = triplet
    caps_mid = len(re.findall(r"(?<=[a-z,;] )[A-Z][a-z]+", text))
    out["specifics"] = bool(re.search(r"\d", text)) or caps_mid >= 2
    return out


# General advice, used to fill up to three or four options after the passage-specific ones. Each has a theme so it
# is skipped when a specific option on the same theme is already there.
_GENERAL = [
    ("memory", "Rewrite it from memory: read the paragraph, close it, and write what you meant in your own words."),
    ("detail", "Add a detail only you know: a name, a date, a number, a place, or what happened next."),
    ("rhythm", "Vary the rhythm: join two short sentences, split one long one, and let one sentence run very short."),
    ("example", "Replace a general claim with a concrete example in the first two sentences, then keep the claim short."),
    ("opening", "If the opening sentence only announces what the paragraph will do, cut it and start with the point."),
    ("aloud", "Read it aloud. Wherever you would not say it that way to a colleague, change it."),
]


def fix_options(reasons: Sequence[str], lexicon: Optional[dict] = None, findings: Optional[dict] = None) -> list[str]:
    """Three or four fixes. With ``findings`` (from :func:`analyze_passage`) the first ones quote the passage itself and
    general advice fills the rest; without, they follow the reasons. Templates only: no model and no key."""
    specific: list[tuple[str, str]] = []
    if findings:
        f = findings
        if f.get("phrases"):
            quoted = ", ".join(f"'{p}'" for p in f["phrases"][:3])
            specific.append(("phrases", f"Stock phrasing: {quoted}. Say each one plainly, or cut it."))
        if f.get("contrast"):
            specific.append(("contrast", f"The 'not just ... but ...' frame (\"{f['contrast']}...\"): state the one claim you actually mean."))
        if f.get("repeated_opener"):
            w, n = f["repeated_opener"]
            specific.append(("opener", f"{n} of {f['sentences']} sentences open with '{w}'. Change at least {max(1, n // 2)} of them."))
        if f.get("sentences", 0) >= 5 and f.get("sd_len", 99) < 0.4 * f.get("mean_len", 1):
            specific.append((
                "rhythm",
                f"The sentences are evenly sized ({f['min_len']} to {f['max_len']} words, average {f['mean_len']:.0f}). Make one very short and let one run long.",
            ))
        if f.get("triplet"):
            ex, n = f["triplet"]
            specific.append(("triplet", f"Lists of three ('{ex}', and {n - 1} more): keep only the item that matters most."))
        if not f.get("specifics"):
            specific.append(("detail", "Nothing here is specific to you: no number, name, date or place. Add one detail only you know first-hand."))
        if f.get("max_len", 0) >= 35:
            specific.append(("split", f"The longest sentence runs {f['max_len']} words and starts '{f['longest_start']}...'. Split it in two."))
    else:
        reasons_text = " ".join(reasons).lower()
        lex = lexicon or {}
        if lex.get("ai_vocabulary", 0) > 0 or lex.get("stock_transitions", 0) > 0 or lex.get("opener_transition", 0) > 0:
            specific.append(("phrases", "Cut the stock phrasing (for example 'it is important to note', 'moreover', 'robust', 'leverage') and say the point plainly."))
        if "predictable" in reasons_text or "uniform" in reasons_text:
            specific.append(("detail", "Replace general statements with something only you would know: a name, a date, a number, what happened next."))
        if "rhythm" in reasons_text or "even" in reasons_text or "length" in reasons_text:
            specific.append(("rhythm", "Vary the rhythm: join two short sentences, split one long one, and let one sentence run very short."))
    options = [text for _, text in specific[:4]]
    used = {key for key, _ in specific[:4]}
    for key, text in _GENERAL:
        if len(options) >= 3:
            break
        if key not in used:
            options.append(text)
            used.add(key)
    return options[:4]


def measured_line(findings: dict) -> str:
    """What the scan measured in the passage, in plain words (shown in the comment)."""
    if not findings or not findings.get("sentences"):
        return ""
    parts = [f"{findings['sentences']} sentences, average {findings['mean_len']:.0f} words (range {findings['min_len']} to {findings['max_len']})"]
    parts.append(f"{len(findings.get('phrases', []))} stock phrase(s)" if findings.get("phrases") else "no stock phrases")
    if findings.get("repeated_opener"):
        w, n = findings["repeated_opener"]
        parts.append(f"{n} sentences start with '{w}'")
    parts.append("with at least one number or name" if findings.get("specifics") else "no numbers, names or dates")
    return "Measured: " + "; ".join(parts) + "."


def suggest_rewrite(text: str, complete: Callable[[str], str], max_words: int = 200) -> str:
    """A draft rewrite of one paragraph from a local model (optional; nothing leaves your PC with Ollama)."""
    words = text.split()
    snippet = text if len(words) <= max_words else " ".join(words[:max_words])
    prompt = (
        "Rewrite the passage below the way a thoughtful person would write it from experience: plain words, varied sentence "
        "length, no stock phrases and no lists of three. Keep every fact and the meaning. Return only the rewritten passage.\n\n" + snippet
    )
    return complete(prompt).strip()


def second_read(passage: str, first_paragraph: str, complete: Callable[[str], str], max_words: int = 350) -> dict:
    """A second reader's view of one flagged passage: what reads as machine-made, and a draft rewrite.

    ``complete`` is any prompt-to-text function. The detector alone decides what is flagged; this only explains
    and suggests. Returns ``{"why": str, "rewrite": str}`` (either may be empty if the reply was unusable).
    """
    words = passage.split()
    context = passage if len(words) <= max_words else " ".join(words[:max_words])
    first = " ".join(first_paragraph.split()[:200])
    prompt = (
        "A statistical detector flagged the passage below as resembling AI-written text. You are a careful editor, "
        "not a detector: do not judge who wrote it. Do two things.\n"
        "1. In two or three sentences, say which specific wording or rhythm choices in THIS passage read as generic or "
        "machine-like (quote short fragments).\n"
        "2. Rewrite only the first paragraph, shown separately, the way the author might write it from experience: "
        "plain words, varied sentence length, no stock phrases, same facts and meaning. Do not invent facts.\n"
        "Reply in exactly this form:\nWHY: <your two or three sentences>\nREWRITE: <the rewritten first paragraph>\n\n"
        f"PASSAGE:\n{context}\n\nFIRST PARAGRAPH TO REWRITE:\n{first}"
    )
    reply = complete(prompt).strip()
    m = re.search(r"WHY:\s*(.*?)\s*REWRITE:\s*(.*)\Z", reply, re.S | re.I)
    if not m:
        return {"why": "", "rewrite": ""}
    return {"why": " ".join(m.group(1).split()), "rewrite": m.group(2).strip()}


def comment_text(flag: dict) -> str:
    opts = flag["options"]
    table = flag.get("table")
    lines = [
        f"{'Table (untested): ' if table else ''}Provenance {flag['id']}: this {'table text' if table else 'passage'} resembles AI text "
        f"(score {flag['probability']:.2f}; {flag['sensitivity']} setting).",
    ]
    if table:
        lines.append("The detector's checks cover ordinary prose only, so treat this as a place to look, not a result.")
    n = len(flag.get("block_indexes", []))
    if n > 1:
        lines.append(f"This flag covers {n} paragraphs ({flag['words']} words, all highlighted). A rescan scores them together, so edit all of them.")
    if flag.get("reasons"):
        lines.append("Why: " + "; ".join(flag["reasons"]) + ".")
    else:
        lines.append("Why: the wording and the sentence rhythm are statistically close to the AI text this tool was calibrated on.")
    if flag.get("measured"):
        lines.append(flag["measured"])
    lines.append("Fix options:")
    lines += [f"{i}. {o}" for i, o in enumerate(opts, 1)]
    if flag.get("second_reader_why"):
        lines.append(f"Second reader ({flag.get('second_reader', 'Claude')}): {flag['second_reader_why']}")
    if flag.get("rewrite"):
        src = flag.get("second_reader") or "a local model"
        lines.append(f"Draft rewrite of the first paragraph (from {src}; make sure it still says what you mean):")
        lines.append(flag["rewrite"])
    lines.append("If this is your own writing, reply KEEP. If AI helped, reply AI-ASSISTED (it will be listed in your disclosure).")
    lines.append("This is evidence to weigh, not a verdict.")
    return "\n".join(lines)


# ---------------------------------------------------------------- flags and ledger


def build_flags(report, parsed, sensitivity: str, lexicon=None, table: bool = False) -> list[dict]:
    """One flag per flagged window. ``report`` is a ScanReport; ``parsed`` the parsed manuscript.

    With ``table`` the flags come from the table passages (ids ``T-001``), which the calibration has not tested.
    """
    from .signals.lexicon import load_lexicon

    lexicon = lexicon or load_lexicon()
    by_index = {b.index: b for b in parsed.blocks if b.part == "body"}
    heading_of = _headings_by_block(parsed)
    flags = []
    for row in report.tables if table else report.windows:
        score = row.get("score")
        if not score or not score.get("flagged"):
            continue
        blocks = [by_index[i] for i in row.get("blocks", []) if i in by_index]
        if not blocks:
            continue
        findings = analyze_passage([b.text for b in blocks], lexicon)
        flags.append(
            {
                "id": f"{'T' if table else 'P'}-{len(flags) + 1:03d}",
                **({"table": True} if table else {}),
                "window": row["id"],
                "section": row["section"],
                "anchors": [b.anchor for b in blocks],
                "block_indexes": [b.index for b in blocks],
                "hash": text_hash([b.text for b in blocks]),
                "heading": heading_of.get(blocks[0].index, (None, 0, 0))[0],  # fallback locator if Word deletes the comment
                "heading_offset": heading_of.get(blocks[0].index, (None, 0, 0))[1],
                "heading_index": heading_of.get(blocks[0].index, (None, 0, 0))[2],
                "words": row["words"],
                "probability": score["probability"],
                "sensitivity": sensitivity,
                "reasons": score.get("reasons", []),
                "options": fix_options(score.get("reasons", []), row.get("lexicon"), findings),
                "measured": measured_line(findings),
                "status": "open",
                "history": [{"when": _now(), "event": "flagged", "probability": score["probability"]}],
            }
        )
    return flags


def build_uncertain(report, parsed, table: bool = False) -> list[dict]:
    """Windows the scan could not clearly call human or AI-like: worth a look, but not flagged."""
    by_index = {b.index: b for b in parsed.blocks if b.part == "body"}
    out = []
    for row in report.tables if table else report.windows:
        score = row.get("score")
        if not score or score.get("flagged") or score.get("label") != "uncertain":
            continue
        blocks = [by_index[i] for i in row.get("blocks", []) if i in by_index]
        if blocks:
            out.append(
                {
                    "id": f"{'TU' if table else 'U'}-{len(out) + 1:03d}",
                    "window": row["id"],
                    "section": row["section"],
                    "anchors": [b.anchor for b in blocks],
                    "words": row["words"],
                    "probability": score["probability"],
                    "reasons": score.get("reasons", []),
                }
            )
    return out


def _norm(text: str) -> str:
    return " ".join((text or "").split()).lower()


def _headings_by_block(parsed) -> dict[int, tuple[str, int, int]]:
    """For every body paragraph: the nearest heading above it (level 1 or 2), how many paragraphs below it, and its position."""
    out: dict[int, tuple[str, int, int]] = {}
    heading, at = None, 0
    for b in parsed.blocks:
        if b.part != "body":
            continue
        if b.heading_level in (1, 2) and not b.is_toc and b.text.strip():
            heading, at = _norm(b.text), b.index
        elif heading is not None:
            out[b.index] = (heading, b.index - at, at)
    return out


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_ledger(
    report,
    flags: list[dict],
    sensitivity: str,
    uncertain: Optional[list[dict]] = None,
    table_flags: Optional[list[dict]] = None,
    table_uncertain: Optional[list[dict]] = None,
) -> dict:
    cal = report.meta.get("calibration", {})
    return {
        "version": LEDGER_VERSION,
        "tool_version": __version__,
        "manuscript": report.meta["file"],
        "created": _now(),
        "sensitivity": sensitivity,
        "threshold": cal.get("threshold"),
        "calibration_created": cal.get("created"),
        "scan_meta": report.meta,  # counts and timings only
        "sections": report.sections,
        "flags": flags,
        "uncertain": uncertain or [],
        "table_flags": table_flags or [],  # kept apart: untested, and they do not count or block
        "table_uncertain": table_uncertain or [],
    }


def save_ledger(ledger: dict, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ledger, indent=1, ensure_ascii=False), encoding="utf-8")
    return path


def load_ledger(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def ledger_counts(ledger: dict, key: str = "flags") -> dict[str, int]:
    out: dict[str, int] = {}
    for f in ledger.get(key, []):
        out[f["status"]] = out.get(f["status"], 0) + 1
    return out


# ---------------------------------------------------------------- the annotated copy


def write_commented_copy(manuscript: str | Path, flags: list[dict], out_path: str | Path):
    """Save a copy of the manuscript with one comment per flag and every flagged paragraph highlighted."""
    parsed = load(manuscript)
    by_index = {b.index: b for b in parsed.blocks if b.part == "body"}
    targets = []
    for f in flags:
        blocks = [by_index[i] for i in f["block_indexes"] if i in by_index]
        for k, b in enumerate(blocks):
            targets.append((b, Annotation(comment=comment_text(f) if k == 0 else None, author=AUTHOR, initials="PV")))
    return annotate(parsed, targets, out_path, overwrite=True)


# ---------------------------------------------------------------- re-scan


def comment_positions(parsed):
    """Body paragraphs in document order, and the comments attached to each (by position in that order).

    Word gives paragraphs new IDs when it saves, so flags are found through their comments, not through IDs.
    """
    comments = {c.comment_id: c for c in parsed.document.comments}
    ordered = [b for b in parsed.blocks if b.part == "body" and b.element is not None]
    start = _w("commentRangeStart")
    cid = f"{{{W}}}id"
    by_pos: dict[int, list] = {}
    for pos, b in enumerate(ordered):
        for el in b.element.iter(start):
            try:
                c = comments.get(int(el.get(cid)))
            except (TypeError, ValueError):
                c = None
            if c is not None:
                by_pos.setdefault(pos, []).append(c)
    return ordered, by_pos


def replies_by_anchor(parsed) -> dict[str, list[str]]:
    """Text of every comment not written by this tool, by the paragraph it is attached to."""
    ordered, by_pos = comment_positions(parsed)
    return {ordered[p].anchor: [c.text or "" for c in cs if (c.author or "") != AUTHOR] for p, cs in by_pos.items() if any((c.author or "") != AUTHOR for c in cs)}


_OWN_ID = re.compile(r"^\s*(?:Table \(untested\):\s*)?Provenance ([PT]-\d+)\b")


def _typed_into_ours(comment_text_now: str, flag: dict) -> str:
    """What the author added to one of this tool's own comments (for example the word KEEP)."""
    original = set(comment_text(flag).splitlines())
    extra = "\n".join(line for line in (comment_text_now or "").splitlines() if line not in original)
    return re.sub(r"reply (?:KEEP|AI-ASSISTED)", "", extra, flags=re.I)


def rescan_ledger(
    reviewed: str | Path,
    ledger: dict,
    model,
    scorer_factory: Optional[Callable[[], object]] = None,
    lexicon=None,
    sensitivity: Optional[str] = None,
    snippets: Optional[dict] = None,
) -> dict:
    """Update every open flag from the edited manuscript. Returns counts of what happened.

    Each flag is found through its Word comment, which stays attached to its paragraph however Word renumbers
    things. Order of checks per flag: your reply (AI-ASSISTED, then KEEP), then a removed comment or paragraph,
    then an edit (re-scored with the saved calibration), else nothing changes. Only edited windows are re-scored.
    """
    from .calibrate import extract_features
    from .signals.lexicon import load_lexicon

    parsed = load(reviewed)
    ordered, by_pos = comment_positions(parsed)
    own_pos: dict[str, tuple[int, str]] = {}
    for pos, cs in by_pos.items():
        for c in cs:
            m = _OWN_ID.match(c.text or "") if (c.author or "") == AUTHOR else None
            if m:
                own_pos[m.group(1)] = (pos, c.text or "")
    sens = sensitivity or ledger.get("sensitivity", "balanced")
    threshold = model.threshold_for(sens) if model else None
    scorer = None
    scorer_ready = False
    lexicon = lexicon or load_lexicon()
    counts = {"rescored": 0, "unchanged": 0}
    headings: dict[str, list[int]] = {}
    for pos, b in enumerate(ordered):
        if b.heading_level in (1, 2) and not b.is_toc and b.text.strip():
            headings.setdefault(_norm(b.text), []).append(pos)
    for f in ledger["flags"] + ledger.get("table_flags", []):
        if f["status"] not in RECHECK_STATES:
            continue
        was_removed = f["status"] == "removed"
        found = own_pos.get(f["id"])
        blocks, thread = [], ""
        if found:
            pos, own_text = found
            first = f["block_indexes"][0]
            blocks = [ordered[pos + (i - first)] for i in f["block_indexes"] if 0 <= pos + (i - first) < len(ordered)]
            spans = [pos + (i - first) for i in f["block_indexes"]]
            others = [c.text or "" for p in spans for c in by_pos.get(p, []) if (c.author or "") != AUTHOR]
            thread = " ".join(others + [_typed_into_ours(own_text, f)])
        reason = "comment no longer found, and the flag has no heading to look under"
        if not blocks and f.get("heading"):
            # the comment went with a paragraph the author replaced: find the passage under its heading instead
            cands = headings.get(f["heading"], [])
            if not cands:
                reason = f"comment no longer found, and the heading '{f['heading'][:40]}' is gone"
            elif len(cands) > 1 and "heading_index" not in f:
                reason = f"comment no longer found, and the heading '{f['heading'][:40]}' appears {len(cands)} times"
            else:
                hp = min(cands, key=lambda c: abs(c - f.get("heading_index", c)))  # the one nearest where it was
                first = f["block_indexes"][0]
                at = [hp + f.get("heading_offset", 1) + (i - first) for i in f["block_indexes"]]
                blocks = [ordered[a] for a in at if 0 <= a < len(ordered) and not (ordered[a].heading_level in (1, 2) and ordered[a].text.strip())]
                found = found or ((-1, "") if blocks else None)
                if not blocks:
                    reason = f"comment no longer found, and nothing remains under the heading '{f['heading'][:40]}'"
        if snippets is not None and blocks:
            snippets[f["id"]] = " ".join(blocks[0].text.split())[:180]
        if _DISCLOSE.search(thread):
            _set(f, "disclosed", "reply: AI-assisted")
        elif _KEEP.search(thread):
            _set(f, "kept", "reply: keep")
        elif not found or not blocks:
            if not was_removed:
                _set(f, "removed", reason)
            elif f["history"][-1].get("event") != reason:
                f["history"].append({"when": _now(), "event": reason})
        else:
            if was_removed:
                f["status"] = "open"
                f["history"].append({"when": _now(), "event": "found again"})
            now_hash = text_hash([b.text for b in blocks])
            if now_hash == f["hash"]:
                counts["unchanged"] += 1
                continue
            if model is None:
                counts["edited_unscored"] = counts.get("edited_unscored", 0) + 1  # edited, but nothing to re-score it with
                continue
            if not scorer_ready:
                scorer = scorer_factory() if scorer_factory else None
                scorer_ready = True
            feats = extract_features("\n".join(b.text for b in blocks), scorer, lexicon)
            p = round(float(model.probability(feats)), 3)
            counts["rescored"] += 1
            detail = {"id": f["id"], "before": f["probability"], "after": p, "threshold": round(float(threshold), 3), "paragraphs": len(blocks)}
            if p >= threshold:  # say what still stands out in the NEW text
                detail["options"] = fix_options([], None, analyze_passage([b.text for b in blocks], lexicon))
            counts.setdefault("details", []).append(detail)
            f["hash"], f["probability"] = now_hash, p
            f["words"] = sum(b.word_count for b in blocks)
            _set(f, "resolved" if p < threshold else "still_flagged", f"re-scored after edit: {p:.2f}", p)
    return counts


def _set(flag: dict, status: str, event: str, probability: Optional[float] = None) -> None:
    flag["status"] = status
    entry = {"when": _now(), "event": event}
    if probability is not None:
        entry["probability"] = probability
    flag["history"].append(entry)


# ---------------------------------------------------------------- HTML report


def html_report(report, ledger: dict, snippets: dict[str, str], path: str | Path) -> Path:
    """A single self-contained HTML page: what was scanned, what was flagged, and where each flag stands."""
    m = report.meta
    cal = m.get("calibration", {})
    counts = ledger_counts(ledger)
    esc = html.escape
    def row(f: dict, status: str) -> str:
        return "<tr><td>{id}</td><td>{sec}</td><td class=n>{w}</td><td class=n>{p:.2f}</td><td>{st}</td><td>{why}</td><td class=snip>{snip}</td></tr>".format(
            id=esc(f["id"]), sec=esc(f["section"] or ""), w=f["words"], p=f["probability"],
            st=esc(status), why=esc("; ".join(f["reasons"])), snip=esc(snippets.get(f["id"], "")),
        )

    rows = [row(f, STATE_TEXT.get(f["status"], f["status"])) for f in ledger["flags"]]
    table_rows = [row(f, STATE_TEXT.get(f["status"], f["status"])) for f in ledger.get("table_flags", [])]
    table_rows += [row(u, "worth a look") for u in ledger.get("table_uncertain", [])]
    tm = m.get("tables") or {}
    table_block = ""
    if table_rows or tm.get("windows"):
        counted = (
            f"{tm.get('windows_scored', 0)} table passages scored ({tm.get('words_scored', 0):,} words), "
            f"{tm.get('windows') - tm.get('windows_scored', 0)} too short to score. " if tm.get("windows") else ""
        )
        table_block = (
            "<h2>Tables (untested)</h2><p class=sub>Short table cells joined into passages. The detector was calibrated and "
            "checked on ordinary prose only, so these scores show where to look and are not counted above. "
            f"{counted}</p>"
            + (
                '<div class="wrap"><table><tr><th>ID</th><th>Section</th><th>Words</th><th>Score</th><th>Status</th><th>Why</th>'
                f"<th>Start of passage</th></tr>{''.join(table_rows)}</table></div>"
                if table_rows else "<p>No table passage was flagged.</p>"
            )
        )
    unc_rows = "".join(
        "<tr><td>{id}</td><td>{sec}</td><td class=n>{w}</td><td class=n>{p:.2f}</td><td>{why}</td><td class=snip>{snip}</td></tr>".format(
            id=esc(u["id"]), sec=esc(u["section"] or ""), w=u["words"], p=u["probability"],
            why=esc("; ".join(u["reasons"])), snip=esc(snippets.get(u["id"], "")),
        )
        for u in ledger.get("uncertain", [])
    )
    unc_block = (
        "<h2>Worth a look (not flagged)</h2><p class=sub>The scan could not clearly call these passages human. "
        "A single such passage between clearly human ones is often just a different kind of writing.</p>"
        '<div class="wrap"><table><tr><th>ID</th><th>Section</th><th>Words</th><th>Score</th><th>Why</th><th>Start of passage</th></tr>'
        + unc_rows + "</table></div>"
        if unc_rows else ""
    )
    sec_rows = "".join(
        f"<tr><td>{esc(s['title'][:70])}</td><td>{esc(s['status'])}</td><td class=n>{s['words']:,}</td><td class=n>{s['windows']}</td></tr>"
        for s in report.sections
    )
    summary = "".join(f"<li>{esc(STATE_TEXT.get(k, k))}: <b>{v}</b></li>" for k, v in sorted(counts.items())) or "<li>No passages flagged.</li>"
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Provenance report</title>
<style>
:root{{color-scheme:light dark;--bg:#fff;--fg:#1d2330;--mut:#5b6575;--line:#d9dde5;--acc:#2456c7}}
@media (prefers-color-scheme:dark){{:root{{--bg:#14171d;--fg:#e6e9ef;--mut:#9aa4b5;--line:#2c3340;--acc:#7da2ff}}}}
body{{background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif;margin:0;padding:24px 16px}}
main{{max-width:1100px;margin:0 auto}} h1{{font-size:1.5rem;margin:0 0 4px}} h2{{font-size:1.1rem;margin:28px 0 8px}}
p.sub{{color:var(--mut);margin:0 0 16px}} table{{border-collapse:collapse;width:100%;font-size:.9rem}}
th,td{{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}} th{{color:var(--mut);font-weight:600}}
td.n{{text-align:right;white-space:nowrap}} td.snip{{color:var(--mut);max-width:34ch}} .wrap{{overflow-x:auto}}
.note{{border-left:3px solid var(--acc);padding:6px 12px;margin:16px 0;color:var(--mut)}}
</style></head><body><main>
<h1>Provenance report</h1>
<p class="sub">{esc(m['file'])} &middot; scanned {esc(ledger['created'])} &middot; {esc(ledger['sensitivity'])} setting (threshold {cal.get('threshold', '?')})</p>
<p class="note">Scores compare each passage with calibration text. They are evidence for you to weigh, not a statement about who wrote it.</p>
<h2>Summary</h2>
<ul><li>{m['words_scored']:,} of {m['words_total']:,} words scored in {m['windows_scored']} windows</li>
<li>{cal.get('windows_flagged', 0)} windows flagged ({cal.get('words_flagged', 0):,} words)</li>{summary}</ul>
<h2>Flagged passages</h2><div class="wrap"><table>
<tr><th>ID</th><th>Section</th><th>Words</th><th>Score</th><th>Status</th><th>Why</th><th>Start of passage</th></tr>{''.join(rows)}</table></div>
{unc_block}
{table_block}
<h2>Sections</h2><div class="wrap"><table><tr><th>Section</th><th>Status</th><th>Words</th><th>Windows</th></tr>{sec_rows}</table></div>
</main></body></html>"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page, encoding="utf-8")
    return path


# ---------------------------------------------------------------- milestone 5: ready check and disclosure


def unresolved(ledger: dict) -> list[dict]:
    """Flags still waiting for the author: open, or still flagged after an edit."""
    return [f for f in ledger["flags"] if f["status"] in OPEN_STATES]


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _units(swaps: list[dict]) -> str:
    """'3 paragraph(s) and 2 sentence(s)': paragraph swaps from Replace, sentence swaps from Suggest in context."""
    sentences = sum(1 for h in swaps if h.get("unit") == "sentence")
    parts = [f"{len(swaps) - sentences} paragraph(s)" if len(swaps) > sentences else "", f"{sentences} sentence(s)" if sentences else ""]
    return " and ".join(x for x in parts if x)


def _after(f: dict) -> str:
    """A replaced passage's score after its last Replace, beside the score it was flagged with."""
    swaps = [h for h in f.get("history", []) if h.get("event") == "replaced" and h.get("score_after") is not None]
    if f.get("status") != "replaced" or not swaps:
        return ""
    return f", {swaps[-1]['score_after']:.2f} after the replacement{'s' if len(swaps) > 1 else ''}"


def disclosure_markdown(ledger: dict, reviewed_name: str, reviewed_sha256: str, edited_unscored: int = 0) -> str:
    """The disclosure statement and integrity report. It states what the author declared and what the tool did,
    and claims nothing about authorship that the author did not attest."""
    meta = ledger.get("scan_meta") or {}
    cal = meta.get("calibration", {})
    flags = [f for f in ledger["flags"] if f["status"] != "superseded"]  # a later scan's passage carries these on
    table_flags = ledger.get("table_flags", [])
    by_status: dict[str, list[dict]] = {}
    for f in flags:
        by_status.setdefault(f["status"], []).append(f)
    for f in table_flags:  # what you declared about a table passage belongs in the statement; unanswered ones do not
        if f["status"] in ("disclosed", "kept"):
            by_status.setdefault(f["status"], []).append(f)
    for f in ledger.get("uncertain", []):  # a passage below the cut-off still counts once a rewrite was swapped in
        if f.get("status") == "replaced":
            by_status.setdefault("replaced", []).append(f)
    replaced = by_status.get("replaced", [])
    # every swap counts, whatever the passage's status now: one kept or declared after a Replace still holds that text
    everything = ledger["flags"] + ledger.get("uncertain", [])
    events = [h for f in everything for h in f.get("history", [])] + ledger.get("edits", [])  # edits: sentence swaps
    rewriters = sorted({h["rewriter"] for h in events if h.get("event") == "replaced" and h.get("rewriter")})
    swaps = [h for h in events if h.get("event") == "replaced" and h.get("after_hash") != h.get("before_hash")]
    redone = {h.get("before_hash") for h in swaps}
    swaps = [h for h in swaps if h.get("after_hash") not in redone]  # a paragraph replaced again counts once, as it is now
    swapped_words = sum(h["words"] for h in swaps) if swaps and all("words" in h for h in swaps) else None
    total_words = meta.get("words_total") or 0
    ai_words = sum(f["words"] for f in by_status.get("disclosed", []))
    pending = unresolved(ledger)
    lines = [f"# Disclosure and integrity report", "", f"Manuscript: **{ledger['manuscript']}**  ", f"Reviewed copy: `{reviewed_name}` (SHA-256 `{reviewed_sha256}`)  ", f"Generated: {_now()} by Provenance {__version__}", ""]
    if pending or edited_unscored:
        lines += [
            "> **NOT READY.** " + (f"{len(pending)} flagged passage(s) are unresolved. " if pending else "")
            + (f"{edited_unscored} edited passage(s) have not been re-scored; run `provenance rescan`. " if edited_unscored else "")
            + "This report describes the current state only.",
            "",
        ]
    lines += ["## Draft disclosure statement", ""]
    if by_status.get("disclosed"):
        pct = f" ({100 * ai_words / total_words:.1f}% of the manuscript)" if total_words else ""
        lines.append(
            f"Portions of this manuscript were written with the assistance of an AI tool: {len(by_status['disclosed'])} passage(s), "
            f"about {ai_words:,} words{pct}, listed below. The author reviewed and edited them. The author states that all other text is their own work."
        )
    if swaps:
        lines.append(
            f"{_units(swaps)}{'' if swapped_words is None else f', about {swapped_words:,} words,'} contain text swapped in from a "
            f"suggested rewrite produced by an AI tool ({', '.join(rewriters) or 'rewriter not recorded'}); the author chose each one."
        )
    if not by_status.get("disclosed") and not swaps:
        lines.append("The author states that this manuscript is their own work and that no passages were written with the assistance of an AI tool.")
    elif not by_status.get("disclosed"):
        lines.append("The author states that all other text is their own work.")
    lines += ["", "_This statement is a draft built from the author's own replies in the review. Edit it to match your publisher's wording._", ""]
    lines += ["## What the scan found", "", f"- Scanned: {meta.get('words_scored', 0):,} of {total_words:,} words in {meta.get('windows_scored', 0)} windows",
              f"- Passages flagged: {len(flags)} (setting: {ledger.get('sensitivity')}, threshold {ledger.get('threshold')})"]
    if table_flags:
        waiting = sum(1 for f in table_flags if f["status"] in OPEN_STATES)
        lines.append(
            f"- Table passages flagged by an untested check: {len(table_flags)} ({waiting} unanswered). "
            "Any you marked AI-assisted or kept are included below."
        )
    lines.append("")
    lines += ["| Outcome | Passages | Words |", "| --- | ---: | ---: |"]
    for key in ("disclosed", "replaced", "kept", "resolved", "removed", "still_flagged", "open"):
        items = by_status.get(key, [])
        if items:
            words = sum(f['words'] for f in items)
            if key == "replaced":  # passages found again after a Replace overlap: count the text swapped in instead
                words = "not recorded" if swapped_words is None else f"{swapped_words:,} swapped in"
            lines.append(f"| {STATE_TEXT[key]} | {len(items)} | {words if isinstance(words, str) else f'{words:,}'} |")
    if not any(by_status.values()):
        lines.append("| (nothing was flagged) | 0 | 0 |")
    for key, title in (("disclosed", "Declared AI-assisted by the author"), ("replaced", "Replaced with a suggested rewrite (AI tool)"), ("kept", "Kept: the author states it is their own writing"), ("resolved", "Resolved by the author's edit"), ("still_flagged", "Unresolved: still flagged after an edit"), ("open", "Unresolved: not yet reviewed")):
        items = by_status.get(key, [])
        if items:
            lines += ["", f"### {title}", ""]
            lines += [f"- {f['id']} - {f['section'] or '(no heading)'}, {f['words']} words, score {f['probability']:.2f}{_after(f)}" for f in items]
    lines += [
        "", "## How to read this", "",
        "- Scores compare each passage with calibration text. They are statistical evidence, not proof of who wrote anything.",
        "- 'Kept' and 'declared AI-assisted' are the author's own statements, recorded from their replies in the Word comments.",
        f"- Calibration: made {cal.get('created') or ledger.get('calibration_created') or 'unknown'}; "
        + ("it passed all its quality gates." if cal.get("gates_passed") else "it did not pass all its quality gates, so scores are indicative only."),
        ("- The Word add-in's Replace swapped the rewrites counted above into the manuscript, each at the author's click. "
         "Nothing else in the text was changed by the tool." if swaps else
         "- The tool changes no text of the manuscript. It adds comments and highlights to a copy."),
        "",
    ]
    return "\n".join(lines)
