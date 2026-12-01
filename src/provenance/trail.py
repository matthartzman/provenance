"""Edit-trail reader: what the DOCX itself records about how the text was written.

Word stamps each run of text with the editing session ("rsid") that created it, and the
file records total editing time, revision count and tracked changes. A long stretch of
text that arrived in a single session with no later editing is a weak hint of a paste.

Two cautions are built in:
  * the trail is only used when it is *reliable*. A file that was regenerated or re-saved
    by a tool (zero recorded editing time, one revision, created and saved minutes apart)
    carries session data that says nothing about how the text was written;
  * even a reliable trail is a hint, never proof. It gets weight only from calibration.
"""

from __future__ import annotations

import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional, Sequence

from lxml import etree

from .docx_io import Block, T, _text_runs, _w

RSID_R = _w("rsidR")


@dataclass
class DocTrail:
    created: Optional[str] = None
    modified: Optional[str] = None
    revision: Optional[int] = None
    total_edit_minutes: Optional[int] = None
    minutes_between_created_and_modified: Optional[float] = None
    tracked_insertions: int = 0
    tracked_deletions: int = 0
    run_sessions: int = 0
    reliable: bool = False
    notes: list[str] = field(default_factory=list)


def _tag(xml: str, name: str) -> Optional[str]:
    m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", xml, re.S)
    return m.group(1).strip() if m else None


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None
    except ValueError:
        return None


def read_doc_trail(path: str | Path) -> DocTrail:
    trail = DocTrail()
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        core = z.read("docProps/core.xml").decode("utf-8", "replace") if "docProps/core.xml" in names else ""
        app = z.read("docProps/app.xml").decode("utf-8", "replace") if "docProps/app.xml" in names else ""
        root = etree.fromstring(z.read("word/document.xml"))
    trail.created, trail.modified = _tag(core, "dcterms:created"), _tag(core, "dcterms:modified")
    rev, minutes = _tag(core, "cp:revision"), _tag(app, "TotalTime")
    trail.revision = int(rev) if rev and rev.isdigit() else None
    trail.total_edit_minutes = int(minutes) if minutes and minutes.isdigit() else None
    c, m = _parse_time(trail.created), _parse_time(trail.modified)
    if c and m:
        trail.minutes_between_created_and_modified = round((m - c).total_seconds() / 60, 1)
    trail.tracked_insertions = len(root.findall(f".//{_w('ins')}"))
    trail.tracked_deletions = len(root.findall(f".//{_w('del')}"))
    trail.run_sessions = len({r.get(RSID_R) for r in root.iter(_w("r")) if r.get(RSID_R)})

    reasons = []
    if not trail.total_edit_minutes:
        reasons.append("Word recorded no editing time")
    if trail.revision is not None and trail.revision <= 1:
        reasons.append("only one revision is recorded")
    if trail.minutes_between_created_and_modified is not None and trail.minutes_between_created_and_modified < 240:
        reasons.append(f"created and last saved {trail.minutes_between_created_and_modified:g} minutes apart")
    if trail.run_sessions < 5:
        reasons.append("too few editing sessions are recorded")
    trail.reliable = not reasons
    if reasons:
        trail.notes.append(
            "Edit-trail evidence is unreliable for this file (" + "; ".join(reasons) + "). "
            "That pattern fits a file that was regenerated or re-saved, so per-paragraph session "
            "data is reported but given no weight. It says nothing about authorship either way."
        )
    return trail


def block_sessions(block: Block) -> Counter:
    """Words per editing session (run rsid) for one paragraph."""
    own = block.element.get(RSID_R)
    counts: Counter = Counter()
    for run in _text_runs(block.element):
        words = len("".join(t.text or "" for t in run.findall(T)).split())
        if words:
            counts[run.get(RSID_R) or own or "?"] += words
    return counts


def window_trail(sessions: Sequence[Counter], doc_totals: Counter) -> dict:
    """Session numbers for one window, from its paragraphs' per-session word counts."""
    total: Counter = Counter()
    for s in sessions:
        total.update(s)
    words = sum(total.values())
    if not words:
        return {"sessions": 0, "top_session_share": None, "top_session_doc_words": None}
    top, top_words = total.most_common(1)[0]
    return {
        "sessions": len(total),
        "top_session_share": round(top_words / words, 3),
        "top_session_doc_words": int(doc_totals.get(top, 0)),
    }
