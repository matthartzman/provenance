"""The scan: segment the manuscript, compute every signal for every window, report.

Without a calibrated model the report holds raw signals. With one (``provenance calibrate``)
each window also gets a calibrated probability, a smoothed flag, a label and the main
reasons. Labels describe how a window compares with calibration text; they are evidence for
you to weigh, never a statement of who wrote it.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import __version__
from .calibrate import CalibratedModel, extract_features, smooth, window_flags
from .docx_io import load
from .segment import SegmentConfig, Segmentation, segment
from .signals.lexicon import Lexicon, load_lexicon
from .signals.style import StyleProfile
from .signals.surprisal import Scorer
from .trail import DocTrail, block_sessions, read_doc_trail, window_trail

LABELS = {"flagged": "resembles AI text", "uncertain": "uncertain", "human": "likely human"}


@dataclass
class ScanReport:
    meta: dict
    trail: dict
    sections: list[dict]
    excluded: dict
    excluded_tables: list[dict]
    windows: list[dict] = field(default_factory=list)
    tables: list[dict] = field(default_factory=list)  # short table cells, scored apart: the calibration has not tested these

    def write(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=1, ensure_ascii=False), encoding="utf-8")
        return path


def segment_config_for(model=None, grid_min_words: int = 20, tables: bool = True, include=(), exclude=()) -> SegmentConfig:
    """The segmentation a scan uses: the window size the calibration was made with, so scores mean what it measured."""
    ww = model.window_words if model else 150
    return SegmentConfig(
        window_words=ww,
        min_window_words=ww // 2 if model and ww > 150 else 0,  # shorter sections still get scored
        grid_cell_min_words=grid_min_words,
        table_passages=tables,
        include_titles=tuple(include or ()),
        exclude_titles=tuple(exclude or ()),
    )


def run_scan(
    path: str | Path,
    *,
    scorer: Optional[Scorer] = None,
    profile: Optional[StyleProfile] = None,
    lexicon: Optional[Lexicon] = None,
    config: Optional[SegmentConfig] = None,
    model: Optional[CalibratedModel] = None,
    progress: Optional[Callable[[int, int], None]] = None,
    sensitivity: str = "balanced",
) -> ScanReport:
    started = time.perf_counter()
    path = Path(path)
    if model and model.surprisal_model and scorer is None:
        raise ValueError(f"this calibration used the language model {model.surprisal_model}; scan with the same model")
    parsed = load(path)
    seg: Segmentation = segment(parsed, config)
    lexicon = lexicon or load_lexicon()
    if model and model.lexicon_version != lexicon.version:
        raise ValueError(f"calibration used lexicon version {model.lexicon_version}, current is {lexicon.version}: recalibrate")
    trail: DocTrail = read_doc_trail(path)
    if profile is None and model and model.profile:
        profile = StyleProfile(**model.profile)

    by_index = {b.index: b for b in parsed.blocks if b.part == "body"}
    every = seg.windows + seg.table_windows
    sessions = {i: block_sessions(by_index[i]) for w in every for i in w.block_indexes}
    doc_totals: Counter = Counter()
    for w in seg.windows:  # the prose only, so its trail figures do not depend on whether tables are scored
        for i in w.block_indexes:
            doc_totals.update(sessions[i])

    rows, feats_by_row = [], {}
    model_seconds = 0.0
    for n, w in enumerate(every):
        text = w.text
        row = {
            "id": w.id,
            "section": w.section_title,
            "words": w.words,
            "paragraphs": len(w.block_indexes),
            "blocks": list(w.block_indexes),
            "first_anchor": by_index[w.block_indexes[0]].anchor,
            "last_anchor": by_index[w.block_indexes[-1]].anchor,
            "insufficient": w.insufficient,
            "_section_index": w.section,
            "_table": n >= len(seg.windows),
        }
        if not w.insufficient:
            t0 = time.perf_counter()
            f = extract_features(text, scorer, lexicon)
            model_seconds += time.perf_counter() - t0
            feats_by_row[w.id] = f
            surp = {k: f[f"surp:{k}"] for k in ("nll_mean", "nll_token_sd", "nll_sentence_sd")}
            row["lexicon"] = {k[4:]: v for k, v in f.items() if k.startswith("lex:")}
            row["style"] = {
                "sent_len_mean": f["sty:sent_len_mean"],
                "sent_len_sd": f["sty:sent_len_sd"],
                "mattr": f["sty:mattr"],
                "distance_from_baseline": profile.distance({k[4:]: v for k, v in f.items() if k.startswith("sty:")}) if profile else None,
            }
            row["trail"] = window_trail([sessions[i] for i in w.block_indexes], doc_totals)
            row["surprisal"] = surp if scorer and surp["nll_mean"] is not None else None
        rows.append(row)
        if progress:
            progress(n + 1, len(every))

    rows, table_rows = rows[: len(seg.windows)], rows[len(seg.windows) :]
    scored = [r for r in rows if not r["insufficient"]]
    table_scored = [r for r in table_rows if not r["insufficient"]]
    threshold = model.threshold_for(sensitivity) if model else 0.0
    if model:
        by_section: dict[tuple[bool, int], list[dict]] = {}
        for r in scored + table_scored:  # tables are smoothed among themselves, never with the prose
            by_section.setdefault((r["_table"], r["_section_index"]), []).append(r)
        for seq in by_section.values():
            probs = [model.probability(feats_by_row[r["id"]]) for r in seq]
            post = smooth(probs, threshold, model.stay)
            marks = window_flags(probs, threshold, model.stay)
            for r, p, s, mark in zip(seq, probs, post, marks):
                f = feats_by_row[r["id"]]
                flagged = bool(mark)
                state = "flagged" if flagged else ("uncertain" if p >= 0.5 * threshold else "human")
                dist = r["style"]["distance_from_baseline"]
                r["score"] = {
                    "probability": round(p, 3),
                    "smoothed": round(float(s), 3),
                    "flagged": flagged,
                    "label": LABELS[state],
                    "reasons": model.reasons(f) if state != "human" else [],
                    "style_vs_yours": model.style_percentile(dist),
                }
    for r in rows + table_rows:
        r.pop("_section_index", None)
        r.pop("_table", None)

    def flagged_in(some: list[dict]) -> list[dict]:
        return [r for r in some if r.get("score", {}).get("flagged")]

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
            "calibrated": model is not None,
        },
        "seconds_total": round(time.perf_counter() - started, 1),
        "seconds_signals": round(model_seconds, 1),
    }
    if model:
        meta["calibration"] = {
            "created": model.created,
            "threshold": round(threshold, 3),
            "sensitivity": sensitivity,
            "gates_passed": model.gates_passed,
            "windows_flagged": len(flagged_in(scored)),
            "words_flagged": sum(r["words"] for r in flagged_in(scored)),
        }
        if not model.gates_passed:
            meta["calibration"]["warning"] = "this calibration did not pass all its gates: treat scores as indicative only"
    if config and config.table_passages:
        meta["tables"] = {
            "windows": len(table_rows),
            "windows_scored": len(table_scored),
            "words_scored": sum(r["words"] for r in table_scored),
            "windows_flagged": len(flagged_in(table_scored)),
            "words_flagged": sum(r["words"] for r in flagged_in(table_scored)),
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
        tables=table_rows,
    )
