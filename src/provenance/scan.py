"""The fast scan: segment the manuscript, compute every signal for every window, report.

Milestone 2 stops at raw signals (fusion and calibration arrive in Milestone 3), but the
report already lists every section and exclusion so nothing is skipped silently.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import __version__
from .docx_io import load
from .segment import SegmentConfig, Segmentation, segment, window_sentence_spans
from .signals.lexicon import Lexicon, lexicon_features, load_lexicon
from .signals.style import StyleProfile, style_features
from .signals.surprisal import Scorer, surprisal_features
from .trail import DocTrail, block_sessions, read_doc_trail, window_trail


@dataclass
class ScanReport:
    meta: dict
    trail: dict
    sections: list[dict]
    excluded: dict
    excluded_tables: list[dict]
    windows: list[dict] = field(default_factory=list)

    def write(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=1, ensure_ascii=False), encoding="utf-8")
        return path


def run_scan(
    path: str | Path,
    *,
    scorer: Optional[Scorer] = None,
    profile: Optional[StyleProfile] = None,
    lexicon: Optional[Lexicon] = None,
    config: Optional[SegmentConfig] = None,
    progress: Optional[Callable[[int, int], None]] = None,
) -> ScanReport:
    started = time.perf_counter()
    path = Path(path)
    parsed = load(path)
    seg: Segmentation = segment(parsed, config)
    lexicon = lexicon or load_lexicon()
    trail: DocTrail = read_doc_trail(path)

    by_index = {b.index: b for b in parsed.blocks if b.part == "body"}
    sessions = {i: block_sessions(by_index[i]) for w in seg.windows for i in w.block_indexes}
    doc_totals: Counter = Counter()
    for s in sessions.values():
        doc_totals.update(s)

    rows = []
    surprisal_seconds = 0.0
    for n, w in enumerate(seg.windows):
        spans = window_sentence_spans(w)
        text = w.text
        sentences = [text[s:e] for s, e in spans]
        style = style_features(text, sentences)
        row = {
            "id": w.id,
            "section": w.section_title,
            "words": w.words,
            "paragraphs": len(w.block_indexes),
            "first_anchor": by_index[w.block_indexes[0]].anchor,
            "last_anchor": by_index[w.block_indexes[-1]].anchor,
            "insufficient": w.insufficient,
            "sentences": len(spans),
        }
        if not w.insufficient:
            row["lexicon"] = lexicon_features(text, w.words, lexicon)
            row["style"] = {
                "sent_len_mean": style["sent_len_mean"],
                "sent_len_sd": style["sent_len_sd"],
                "mattr": style["mattr"],
                "distance_from_baseline": profile.distance(style) if profile else None,
            }
            row["trail"] = window_trail([sessions[i] for i in w.block_indexes], doc_totals)
            if scorer:
                t0 = time.perf_counter()
                row["surprisal"] = surprisal_features(scorer.score(text), spans)
                surprisal_seconds += time.perf_counter() - t0
            else:
                row["surprisal"] = None
        rows.append(row)
        if progress:
            progress(n + 1, len(seg.windows))

    scored = [r for r in rows if not r["insufficient"]]
    meta = {
        "tool_version": __version__,
        "file": path.name,
        "words_total": seg.total_words,
        "words_scored": seg.scored_words,
        "windows": len(rows),
        "windows_scored": len(scored),
        "windows_insufficient": len(rows) - len(scored),
        "signals": {
            "surprisal": scorer is not None,
            "style_baseline": profile is not None,
            "lexicon_version": lexicon.version,
            "edit_trail_reliable": trail.reliable,
        },
        "seconds_total": round(time.perf_counter() - started, 1),
        "seconds_surprisal": round(surprisal_seconds, 1),
    }
    sections = [
        {
            "title": s.title,
            "kind": s.kind,
            "region": s.region,
            "status": "skipped: " + s.excluded_reason if s.excluded_reason else ("scored" if s.scored_words else "nothing to score"),
            "words": s.words,
            "scored_words": s.scored_words,
            "windows": s.windows,
        }
        for s in seg.sections
        if s.words or s.excluded_reason
    ]
    return ScanReport(
        meta=meta,
        trail=asdict(trail),
        sections=sections,
        excluded=seg.excluded,
        excluded_tables=seg.excluded_tables,
        windows=rows,
    )
