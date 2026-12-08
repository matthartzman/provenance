"""The review ledger for a document reviewed in Word: one file per document, kept across scans.

It uses the CLI's ledger format (``remediate.new_ledger``), so ``disclosure_markdown`` reads it unchanged. A
passage found again on a later scan keeps its id and history; a new one gets the next free id.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Optional
from urllib.parse import unquote

from ..remediate import OPEN_STATES, _now, load_ledger, new_ledger, save_ledger
from .install import ADDIN_HOME


def ledger_path(doc_path: str, home: Path = ADDIN_HOME) -> Path:
    key = os.path.normcase(os.path.normpath(doc_path or "untitled"))
    return Path(home) / "ledgers" / f"{hashlib.sha1(key.encode('utf-8')).hexdigest()[:16]}.ledger.json"


def _display_name(doc_path: str) -> str:
    name = (doc_path or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return name or "Untitled document"


def _merge(items: list[dict], existing: list[dict], key, prefix: str, ids: dict) -> None:
    known = {key(f): f for f in existing}
    n = max((int(f["id"].split("-")[-1]) for f in existing if f["id"].split("-")[-1].isdigit()), default=0)
    for item in items:
        k = key(item)
        if k in known:
            ids[item["id"]] = known[k]["id"]
            continue
        n += 1
        new = dict(item, id=f"{prefix}-{n:03d}")
        new.setdefault("status", "open")
        new.setdefault("history", [{"when": _now(), "event": "flagged" if prefix == "P" else "uncertain", "probability": item.get("probability")}])
        existing.append(new)
        known[k] = new
        ids[item["id"]] = new["id"]


def open_ledger(doc_path: str, report, flags: list[dict], uncertain: list[dict], sensitivity: str, home: Path = ADDIN_HOME) -> tuple[dict, dict]:
    """Load (or start) this document's ledger, add this scan's passages, save it; return it and scan id -> ledger id."""
    path = ledger_path(doc_path, home)
    if path.exists():
        led = load_ledger(path)
    else:
        led = new_ledger(report, [], sensitivity, uncertain=[])
    led["manuscript"] = _display_name(doc_path)
    led["scan_meta"] = {**report.meta, "file": led["manuscript"]}
    led["sensitivity"] = sensitivity
    led["doc_path"] = doc_path  # so `disclose --addin` can find this ledger from the document
    led.setdefault("uncertain", [])
    ids: dict[str, str] = {}
    _merge(flags, led["flags"], lambda f: f["hash"], "P", ids)
    _retire(led["flags"], {ids[f["id"]] for f in flags})
    _merge(uncertain, led["uncertain"], lambda u: tuple(u.get("anchors") or [u["window"]]), "U", ids)
    save_ledger(led, path)
    return led, ids


def _retire(entries: list[dict], current: set) -> None:
    """Open flags this scan did not find again. Where this scan flags the same paragraphs under a new passage (their
    text changed, so the passage did too), the new one carries them on; otherwise they are no longer flagged.
    Replaced, kept and declared ones keep their status: what the author did stays on the record."""
    blocks = {b for f in entries if f["id"] in current for b in f.get("block_indexes") or []}
    for f in entries:
        if f["id"] in current or f["status"] not in OPEN_STATES:
            continue
        f["status"] = "superseded" if blocks & set(f.get("block_indexes") or []) else "resolved"
        f.setdefault("history", []).append({"when": _now(), "event": "rescanned", "outcome": f["status"]})


def ledgers_for(doc: Path, home: Path = ADDIN_HOME) -> list[Path]:
    """The add-in ledgers for this document: the one kept under its full path, else any whose file name matches
    (Word records a web address for a document opened from OneDrive or SharePoint)."""
    for exact in {ledger_path(str(Path(doc).absolute()), home), ledger_path(str(Path(doc).resolve()), home)}:
        if exact.is_file():
            return [exact]
    found = []
    for path in sorted((Path(home) / "ledgers").glob("*.ledger.json")):
        try:
            led = load_ledger(path)
        except (OSError, ValueError):
            continue
        if unquote(_display_name(led.get("doc_path") or "")).lower() == Path(doc).name.lower():
            found.append(path)
    return found


def find(led: dict, ledger_id: str) -> Optional[dict]:
    return next((f for f in led["flags"] + led.get("uncertain", []) if f["id"] == ledger_id), None)


def record_replace(led: dict, ledger_id: str, before_hash: str, after_hash: str, rewriter: str, score_before: float, score_after: float,
                   words: Optional[int] = None) -> None:
    """Mark a passage as containing a suggested rewrite the author swapped in."""
    item = find(led, ledger_id)
    if item is None:
        raise KeyError(ledger_id)
    item["status"] = "replaced"
    item.setdefault("history", []).append(
        {
            "when": _now(),
            "event": "replaced",
            "rewriter": rewriter,
            "before_hash": before_hash,
            "after_hash": after_hash,
            "score_before": score_before,
            "score_after": score_after,
            **({} if words is None else {"words": words}),  # the length of the text swapped in, for the disclosure
        }
    )


DECISIONS = {"keep": "kept", "disclose": "disclosed"}


def record_decision(led: dict, ledger_id: str, decision: str) -> str:
    """The author's answer from the panel: keep (their own writing) or disclose (AI-assisted). The latest answer stands."""
    if decision not in DECISIONS:
        raise ValueError("Choose Keep or Declare AI-assisted.")
    item = find(led, ledger_id)
    if item is None:
        raise KeyError(ledger_id)
    item["status"] = DECISIONS[decision]
    item.setdefault("history", []).append({"when": _now(), "event": f"add-in: {decision}"})
    return item["status"]


def record_edit(led: dict, unit: str, before_hash: str, after_hash: str, rewriter: str, words: int, passage: Optional[str]) -> None:
    """A smaller swap than a paragraph (a sentence from "Suggest in context"), written by the rewriter and chosen by the
    author; kept apart from the flags because the sentence may sit outside any flagged passage."""
    led.setdefault("edits", []).append({"when": _now(), "event": "replaced", "unit": unit, "rewriter": rewriter,
                                        "before_hash": before_hash, "after_hash": after_hash, "words": words, "passage": passage})


UNDONE = "replaced, then undone"


def record_undo(led: dict, before_hash: str, after_hash: str) -> None:
    """The author took a swap back: its text is no longer in the file, so it no longer counts as swapped in."""
    def mark(events: list[dict]) -> bool:
        found = [e for e in events if e.get("event") == "replaced" and (e.get("before_hash"), e.get("after_hash")) == (before_hash, after_hash)]
        for e in found:
            e["event"] = UNDONE
        return bool(found)

    mark(led.get("edits", []))
    for item in led["flags"] + led.get("uncertain", []):
        if mark(item.get("history", [])) and item.get("status") == "replaced":
            if not any(e.get("event") == "replaced" for e in item["history"]):
                item["status"] = "open"
