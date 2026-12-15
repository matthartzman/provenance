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
    """Group headers' ranges, e.g. {"strong": ">50×", "mild": "10–50×", "weak": "<10×"}; {} without a table."""
    hi = cal.ratio_for(cal.threshold_for("strict"))
    lo = cal.ratio_for(cal.threshold_for(sensitivity))
    if hi is None or lo is None:
        return {}
    h, l = _times(hi[0]), _times(lo[0])
    return {"strong": f">{h}×", "mild": f"{l}–{h}×", "weak": f"<{l}×"}  # symbols keep each group header on one line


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


def locate_blocks(indexes: list[int], where: dict, blocks: dict) -> dict:
    """Where a stretch of the document is in Word: its first block that Word has, by place, hash and an excerpt."""
    for i in indexes:
        if where.get(i) is not None:
            return {"word_index": where[i], "hash": para_hash(blocks[i]), "excerpt": blocks[i][:100]}
    return {"word_index": None, "hash": None, "excerpt": ""}


MIN_DROP = 0.05  # a paragraph whose removal moves the passage less than this does not stand out


def pinpoint(texts: list[str], positions: list[int], score: float, score_fn) -> tuple[dict[int, dict], bool]:
    """Which paragraphs drive a passage's score: rescore the passage with each one left out.

    A paragraph is key when leaving it out lowers the score by at least half the largest drop (and at least
    ``MIN_DROP``). When no paragraph moves the score that much, the whole passage reads that way: all are key and
    ``spread`` is True. The scores stay those of the calibrated detector; only the comparison is new.
    """
    if len(positions) < 2:
        return {pos: {"without": None, "drop": None, "key": True} for pos in positions}, False
    out = {}
    for pos in positions:
        without = round(float(score_fn(texts[:pos] + texts[pos + 1 :])), 3)
        out[pos] = {"without": without, "drop": round(score - without, 3)}
    top = max(v["drop"] for v in out.values())
    spread = top < MIN_DROP
    for v in out.values():
        v["key"] = spread or v["drop"] >= max(MIN_DROP, 0.5 * top)
    return out, spread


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
        """The probability of a passage made of these paragraphs, scored exactly as a scan window is."""
        return self.passage_both(texts)[0]

    def passage_both(self, texts: list[str]) -> tuple[float, float]:
        """The passage's probability and its raw score before calibration (which keeps moving where the
        probability is flat). A calibration without a raw score gives the probability twice."""
        text = "\n".join(normalise(t) for t in texts)
        with self.scoring:
            feats = extract_features(text, self.scorer, self.lexicon)
            p = float(self.cal.probability(feats))
            return p, (float(self.cal.logit(feats)) if hasattr(self.cal, "logit") else p)

    def logit_at(self, p: float) -> float:
        """The raw score up to which the calibrated probability stays at or below ``p``."""
        xs, ys = getattr(self.cal, "iso_x", None), getattr(self.cal, "iso_y", None)
        if not xs:
            return p
        below = [x for x, y in zip(xs, ys) if y <= p]
        return float(below[-1]) if below else float(xs[0])

    def threshold(self, sensitivity: str) -> float:
        return float(self.cal.threshold_for(sensitivity))

    # ------------------------------------------------------------ scanning

    def scan_progress(self) -> dict:
        """Where the current (or last) scan is: phase, windows scored of the total, and seconds since it started."""
        p = dict(self._progress)
        start, end, phase_start = p.pop("started"), p.pop("finished"), p.pop("phase_started", None)
        now = end if end is not None else self.clock()
        p["elapsed"] = None if start is None else round(now - start, 1)
        p["phase_elapsed"] = None if phase_start is None else round(now - phase_start, 1)
        return p

    def _pinpoint_all(self, passages: list[dict], sensitivity: str) -> None:
        """Strong and Mild passages get per-paragraph figures; Weak ones are below the cut-off, so all stay marked."""
        todo = [p for p in passages if p["group"] in ("strong", "mild") and len(p["paragraphs"]) > 1]
        self._progress.update(phase="pinpointing", done=0, total=sum(len(p["paragraphs"]) for p in todo), phase_started=self.clock())
        def counted(texts):
            raw = self.passage_both(texts)[1]
            self._progress["done"] += 1
            return raw

        for p in passages:
            self.pinpoint_one(p, sensitivity, counted)

    def pinpoint_one(self, p: dict, sensitivity: str, score_fn=None) -> None:
        """One passage's per-paragraph figures; ``score_fn`` gives the raw score of the passage with a paragraph left out."""
        p["spread"] = False
        if p["group"] not in ("strong", "mild") or len(p["paragraphs"]) < 2:
            for para in p["paragraphs"]:
                para.update(without=None, drop=None, key=True, toward=None)
            return
        # on the raw score: the shown probability is flat at the top, so leaving a paragraph out often shows no change
        base, cut = self.passage_both(p["texts"])[1], self.logit_at(self.threshold(sensitivity))
        figures, p["spread"] = pinpoint(p["texts"], [x["pos"] for x in p["paragraphs"]], base,
                                        score_fn or (lambda texts: self.passage_both(texts)[1]))
        for para in p["paragraphs"]:
            f = figures[para["pos"]]
            toward = None if base <= cut else round(min(1.0, max(0.0, f["drop"] / (base - cut))), 2)
            para.update(f, toward=toward)

    def set_scan_phase(self, phase: str, finished: bool = False) -> None:
        now = self.clock()
        self._progress.update(phase=phase, phase_started=now, finished=now if finished else None)

    def scan(self, docx_bytes: bytes, word_paragraphs: list[str], sensitivity: str, doc_path: str = "") -> dict:
        now = self.clock()
        self._progress = {"phase": "reading", "done": 0, "total": 0, "started": now, "phase_started": now, "finished": None}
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
        began = self.clock()
        self._pinpoint_all(passages, sensitivity)
        analyzing = round(self.clock() - began, 1)
        self._progress["analyzing"] = analyzing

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
            "tables": [{"id": f["id"], "score": f["probability"], "section": f["section"], "words": f["words"],
                        **locate_blocks(f["block_indexes"], where, blocks)} for f in table_flags],
            "unmatched": unmatched,
            "short": [{"id": f"S-{n:03d}", "section": r["section"], "words": r["words"], **locate_blocks(r["blocks"], where, blocks)}
                      for n, r in enumerate((r for r in report.windows if r.get("insufficient")), 1)],
            "words_scored": report.meta.get("words_scored"),
            "timings": {"analyzing": analyzing, "loading": 0.0},  # seconds; the panel shows each step's time
        }
