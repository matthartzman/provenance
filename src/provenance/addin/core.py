"""What the add-in's service does with a document: scan it, group the passages, and rescore edited passages.

The detector, cut-offs and flags are the CLI's own (``run_scan``, ``build_flags``, ``build_uncertain``); this
module only arranges them for the panel and maps them onto the paragraphs Word reports.
"""

from __future__ import annotations

import hashlib
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Optional

from ..calibrate import extract_features
from ..docx_io import load
from ..integrity import check_docx
from ..remediate import build_flags, build_uncertain
from ..scan import run_scan, segment_config_for
from ..segment import normalise
from .install import ADDIN_HOME

KEEP_SCANS = 5
GROUP_ORDER = {"strong": 0, "mild": 1, "weak": 2}


def para_hash(text: str) -> str:
    return hashlib.sha1(normalise(text).encode("utf-8")).hexdigest()[:16]


def group_for(score: dict, cal, sensitivity: str) -> Optional[str]:
    """strong / mild / weak, or None for passages that read as likely human."""
    if score.get("flagged"):
        return "strong" if score["probability"] > cal.threshold_for("strict") else "mild"
    if score.get("label") == "uncertain":
        return "weak"
    return None


def _times(r: float) -> str:
    return f"{r:.0f}" if r >= 10 else f"{r:.1f}".rstrip("0").rstrip(".")


def ranges(cal, sensitivity: str) -> dict:
    """Group headers' ranges, e.g. {"strong": "over 50×", "mild": "10–50×", "weak": "under 10×"}; {} without a table."""
    hi = cal.ratio_for(cal.threshold_for("strict"))
    lo = cal.ratio_for(cal.threshold_for(sensitivity))
    if hi is None or lo is None:
        return {}
    h, l = _times(hi[0]), _times(lo[0])
    return {"strong": f"over {h}×", "mild": f"{l}–{h}×", "weak": f"under {l}×"}


def map_paragraphs(block_texts: list[str], word_paragraphs: list[str]) -> list[Optional[int]]:
    """Index of each block's paragraph in Word's list, matched in document order; None where it is not there."""
    norm = [normalise(t) for t in word_paragraphs]
    out: list[Optional[int]] = []
    pos = 0
    for text in block_texts:
        target = normalise(text)
        hit = next((i for i in range(pos, len(norm)) if norm[i] == target), None)
        out.append(hit)
        if hit is not None:
            pos = hit + 1
    return out


def block_positions(order: list[int], blocks: dict[int, str], word_paragraphs: list[str]) -> dict[int, Optional[int]]:
    """Word paragraph index of every body block, matched in document order over ALL blocks, so a flagged paragraph
    is never matched to an earlier, unflagged copy of the same text."""
    return dict(zip(order, map_paragraphs([blocks[i] for i in order], word_paragraphs)))


class Engine:
    """The detector, loaded once, plus the last few scans so suggestions and replacements can refer to them."""

    def __init__(self, cal, scorer, lexicon, home: Path = ADDIN_HOME):
        self.cal, self.scorer, self.lexicon, self.home = cal, scorer, lexicon, Path(home)
        self.scans: "OrderedDict[str, dict]" = OrderedDict()
        self.scoring = threading.RLock()  # the language model's tokenizer is not safe across threads
        self.clock = time.monotonic
        self._progress = {"phase": "idle", "done": 0, "total": 0, "started": None, "finished": None}

    @classmethod
    def load_default(cls, calibration: Path = Path("calibration/model.json")) -> "Engine":
        from ..calibrate import CalibratedModel
        from ..signals.lexicon import load_lexicon

        if not calibration.is_file():
            raise FileNotFoundError(f"no calibration at {calibration}: run `provenance calibrate` first")
        cal = CalibratedModel.load(calibration)
        scorer = None
        if cal.surprisal_model:
            from ..signals.surprisal import HFScorer

            scorer = HFScorer(cal.surprisal_model)
        return cls(cal, scorer, load_lexicon())

    # ------------------------------------------------------------ scoring

    def passage_score(self, texts: list[str]) -> float:
        """The raw probability of a passage made of these paragraphs, scored exactly as a scan window is."""
        text = "\n".join(normalise(t) for t in texts)
        with self.scoring:
            return float(self.cal.probability(extract_features(text, self.scorer, self.lexicon)))

    def threshold(self, sensitivity: str) -> float:
        return float(self.cal.threshold_for(sensitivity))

    # ------------------------------------------------------------ scanning

    def scan_progress(self) -> dict:
        """Where the current (or last) scan is: phase, windows scored of the total, and seconds since it started."""
        p = dict(self._progress)
        start, end = p.pop("started"), p.pop("finished")
        p["elapsed"] = None if start is None else round((end if end is not None else self.clock()) - start, 1)
        return p

    def set_scan_phase(self, phase: str, finished: bool = False) -> None:
        self._progress.update(phase=phase, finished=self.clock() if finished else None)

    def scan(self, docx_bytes: bytes, word_paragraphs: list[str], sensitivity: str, doc_path: str = "") -> dict:
        self._progress = {"phase": "reading", "done": 0, "total": 0, "started": self.clock(), "finished": None}
        try:
            out = self._scan(docx_bytes, word_paragraphs, sensitivity, doc_path)
        except BaseException:
            self.set_scan_phase("failed", finished=True)
            raise
        self.set_scan_phase("done", finished=True)
        return out

    def _scored(self, done: int, total: int) -> None:
        self._progress.update(phase="scoring", done=done, total=total)

    def _scan(self, docx_bytes: bytes, word_paragraphs: list[str], sensitivity: str, doc_path: str = "") -> dict:
        if sensitivity not in ("strict", "balanced", "sensitive"):
            raise ValueError("sensitivity must be strict, balanced or sensitive")
        tmp = self.home / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        path = tmp / f"{uuid.uuid4().hex}.docx"
        path.write_bytes(docx_bytes)
        try:
            check = check_docx(path)
            if not check.ok:
                raise ValueError("Word sent a document that could not be read: " + "; ".join(check.problems))
            parsed = load(path)
            with self.scoring:
                report = run_scan(path, scorer=self.scorer, model=self.cal, sensitivity=sensitivity, config=segment_config_for(self.cal), progress=self._scored)
            flags = build_flags(report, parsed, sensitivity, self.lexicon)
            uncertain = build_uncertain(report, parsed)
            table_flags = build_flags(report, parsed, sensitivity, self.lexicon, table=True)
        finally:
            path.unlink(missing_ok=True)

        blocks = {b.index: b.text for b in parsed.blocks if b.part == "body"}
        by_window = {f["window"]: f for f in flags}
        unsure_by_window = {u["window"]: u for u in uncertain}
        passages, unmatched = [], []
        rows = [r for r in report.windows if r.get("score")]
        group_of = {r["id"]: group_for(r["score"], self.cal, sensitivity) for r in rows}
        marked_rows = [r for r in rows if group_of[r["id"]]]
        where = block_positions(sorted(blocks), blocks, word_paragraphs)
        for r in marked_rows:
            group, score = group_of[r["id"]], r["score"]
            source = by_window.get(r["id"]) or unsure_by_window.get(r["id"]) or {}
            ratio = self.cal.ratio_for(score["probability"]) if hasattr(self.cal, "ratio_for") else None
            paras = [
                {"word_index": where[i], "text": blocks[i], "hash": para_hash(blocks[i]), "block": i, "pos": k}
                for k, i in enumerate(r["blocks"])
            ]
            passage = {
                "id": source.get("id", f"W-{r['id']}"),
                "window": r["id"],
                "group": group,
                "score": score["probability"],
                "smoothed_only": bool(score.get("flagged")) and score["probability"] <= self.threshold(sensitivity),
                "ratio": ratio[0] if ratio else None,
                "ratio_floored": ratio[1] if ratio else False,
                "reasons": score.get("reasons", []),
                "tip": (source.get("options") or [""])[0],
                "section": r.get("section"),
                "words": r.get("words"),
                "paragraphs": [p for p in paras if p["word_index"] is not None],
                "texts": [blocks[i] for i in r["blocks"]],  # the whole window, for rescoring; kept on this side only
            }
            for p in paras:
                if p["word_index"] is None:
                    unmatched.append({"passage": passage["id"], "excerpt": p["text"][:80]})
            passages.append(passage)
        passages.sort(key=lambda p: (GROUP_ORDER[p["group"]], p["window"]))

        scan_id = uuid.uuid4().hex[:12]
        self.scans[scan_id] = {
            "report": report,
            "blocks": blocks,
            "flags": flags,
            "uncertain": uncertain,
            "passages": {p["id"]: p for p in passages},
            "word_paragraphs": len(word_paragraphs),
            "sensitivity": sensitivity,
            "doc_path": doc_path,
        }
        while len(self.scans) > KEEP_SCANS:
            self.scans.popitem(last=False)
        return {
            "scan_id": scan_id,
            "sensitivity": sensitivity,
            "threshold": self.threshold(sensitivity),
            "gates_passed": bool(getattr(self.cal, "gates_passed", False)),
            "ranges": ranges(self.cal, sensitivity) if hasattr(self.cal, "ratio_for") else {},
            "passages": [{k: v for k, v in p.items() if k != "texts"} for p in passages],
            "tables": [{"id": f["id"], "score": f["probability"], "section": f["section"], "words": f["words"]} for f in table_flags],
            "unmatched": unmatched,
            "words_scored": report.meta.get("words_scored"),
        }
