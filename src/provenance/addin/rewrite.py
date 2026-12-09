"""Rewrites of flagged paragraphs in the author's style, offered only when the detector scores them lower.

A rewrite is tested inside its passage: the other paragraphs stay as they are and the passage's raw score is
recomputed, exactly as a scan scores a window. Rewrites are prepared one paragraph at a time in a background
thread (Strong first, then Mild; Weak only when asked) and cached on disk by paragraph text and rewriter.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Callable, Optional, Sequence

from ..aigen import OllamaError, tidy
from ..segment import normalise

TEMPERATURES = (0.7, 1.0)
INSTRUCTIONS = (
    "Rewrite the passage below the way a thoughtful person would write it from experience: plain words, varied sentence "
    "length, no stock phrases and no lists of three. Keep every fact and the meaning. Return only the rewritten passage."
)
GROUP_RANK = {"strong": 0, "mild": 1, "weak": 2}
TO_CLAUDE = "Rewriting switched to Claude, so the run stopped."
IDLE_RUN = {"state": "idle", "done": 0, "total": 0, "doc": "", "reason": "", "started": None, "ended": None}


# ---------------------------------------------------------------- style excerpts


def own_samples(sources_file: Path, words: int = 150, include_undated: bool = False) -> list:
    """The author's own writing from the sources file: dated mail (and, if asked, long documents). Loads nothing else."""
    from ..corpus import load_own_docx
    from ..mail import load_mail
    from ..sources import OWN_STRATA, _resolve, load_specs

    out = []
    for spec in load_specs(sources_file):
        if spec.stratum not in OWN_STRATA or not spec.attested or spec.role == "test":
            continue
        path = _resolve(spec.path, Path(sources_file))
        if not path.exists():
            continue
        if spec.kind == "email-export":
            for f in sorted(path.glob("*.mbox")) if path.is_dir() else [path]:
                out += load_mail(f, spec.stratum, spec.date_from, spec.date_limit, spec.my_addresses, window_words=words).samples
        elif spec.kind == "docx" and include_undated:
            for f in sorted(p for p in path.rglob("*.docx") if not p.name.startswith("~$")) if path.is_dir() else [path]:
                try:
                    out += load_own_docx(f, spec.only, window_words=words, stratum=spec.stratum)
                except Exception:  # a damaged file only costs an excerpt
                    continue
    return out


def pick_excerpts(samples: list, exclude_text: str, n: int = 3, words: int = 150, include_undated: bool = False, seed: int = 0) -> list[str]:
    """Up to ``n`` excerpts written before 2022 (undated ones only if asked), none found in ``exclude_text``."""
    doc = normalise(exclude_text)
    ok = []
    for s in samples:
        dated_ok = s.year is not None and s.year < 2022
        if not (dated_ok or (include_undated and s.year is None)):
            continue
        text = " ".join(s.text.split()[:words])
        if text and normalise(text) not in doc:
            ok.append(text)
    random.Random(seed).shuffle(ok)
    return ok[:n]


def _keep_line(keep: Sequence[str]) -> list[str]:
    """For a web page: the words that carry its links and formatting, which a rewrite must not lose."""
    words = "; ".join(f'"{w}"' for w in dict.fromkeys(keep))
    return [f"Keep these words exactly as they are, once each: {words}."] if words else []


def rewrite_prompt(paragraph: str, excerpts: list[str], keep: Sequence[str] = ()) -> str:
    parts = [INSTRUCTIONS]
    if excerpts:
        parts.append(
            "Match the voice of these excerpts by the same author (do not copy their content):\n\n"
            + "\n\n---\n\n".join(excerpts)
        )
    parts.append(f"Keep it about the same length as the passage ({len(paragraph.split())} words).")
    parts += _keep_line(keep)
    parts.append("PASSAGE:\n" + paragraph)
    return "\n\n".join(parts)


def whole_prompt(paragraphs: list[str], excerpts: list[str], keep: Sequence[str] = ()) -> str:
    """Ask for a whole passage rewritten in one go, keeping its paragraphs so each can be put back in its place."""
    n = len(paragraphs)
    parts = [INSTRUCTIONS]
    if excerpts:
        parts.append(
            "Match the voice of these excerpts by the same author (do not copy their content):\n\n"
            + "\n\n---\n\n".join(excerpts)
        )
    parts.append(f"The passage has {n} paragraphs, separated by blank lines. Return exactly {n} paragraphs, separated by "
                 "blank lines, each about the same length as the one it replaces.")
    parts += _keep_line(keep)
    parts.append("PASSAGE:\n" + "\n\n".join(paragraphs))
    return "\n\n".join(parts)


def _blocks(reply: str) -> list[str]:
    return [b.strip() for b in re.split(r"\n\s*\n", tidy(reply).strip()) if b.strip()]


def split_paragraphs(reply: str, n: int) -> Optional[list[str]]:
    """The reply's paragraphs, or None unless there are exactly ``n``."""
    parts = _blocks(reply)
    return parts if len(parts) == n else None


def sentence_prompt(sentence: str, paragraph: str, avoid: str, excerpts: list[str]) -> str:
    """Ask for three versions of one sentence that do without a stock phrase or pattern."""
    parts = [
        "Rewrite the SENTENCE below three different ways. Keep its meaning and every fact. "
        f"Do not use {avoid}, and avoid stock phrasing such as 'delve', 'moreover', 'crucial', em dashes and "
        "'not just X, but Y'. Write plainly, as the author of the excerpts would. "
        "Return exactly three lines, one version per line, with no numbering, quotes or commentary."
    ]
    if excerpts:
        parts.append("The author's own writing, for voice only (do not copy its content):\n\n" + "\n\n---\n\n".join(excerpts))
    parts.append("The paragraph around it, for context only (do not rewrite it):\n" + paragraph)
    parts.append("SENTENCE:\n" + sentence)
    return "\n\n".join(parts)



def parse_versions(reply: str, n: int = 3) -> list[str]:
    """The versions in a reply, one per line, without numbering, bullets or wrapping quotes."""
    out = []
    for line in tidy(reply).splitlines():
        line = re.sub(r"^\s*(?:\d+[.)]|[-*•])\s*", "", line).strip().strip('"“”').strip()
        if line and line not in out:
            out.append(line)
    return out[:n]


# ---------------------------------------------------------------- testing a rewrite


MIN_RAW_GAIN = 0.05  # a rewrite must lower the raw score by at least this much to be offered


def qualify(engine, passage_texts: list[str], index: int, candidate: str, original: float, cutoff: float,
            original_raw: Optional[float] = None, cutoff_raw: Optional[float] = None) -> Optional[dict]:
    """The rewrite with its new passage score, or None if it does not lower the score.

    With raw scores (the detector's score before calibration) the test is on those: the calibrated probability is
    flat over wide stretches (every raw score from 2.73 to 4.20 shows 0.95), so a rewrite can move a passage a long
    way toward the cut-off while the shown score stays put. ``toward`` is how much of the way it moved it (0-1).
    """
    texts = list(passage_texts)
    texts[index] = candidate
    if original_raw is not None and hasattr(engine, "passage_both"):
        score, raw = engine.passage_both(texts)
        if raw > original_raw - MIN_RAW_GAIN:
            return None
        toward = None if cutoff_raw is None or original_raw <= cutoff_raw else round(min(1.0, (original_raw - raw) / (original_raw - cutoff_raw)), 2)
        score = round(float(score), 3)
        return {"text": candidate, "score": score, "clears": score <= cutoff, "toward": toward}
    score = round(float(engine.passage_score(texts)), 3)
    if score >= original:
        return None
    return {"text": candidate, "score": score, "clears": score <= cutoff}


def target_for(score: float, cutoff: float) -> tuple[str, float]:
    """The next zone down the meter: under the line for a flagged passage, Clear (below half the line) for one under it."""
    return ("line", cutoff) if score > cutoff else ("clear", 0.5 * cutoff)


def _score_and_raw(engine, texts: list[str]) -> tuple[float, float]:
    if hasattr(engine, "passage_both"):
        score, raw = engine.passage_both(texts)
        return float(score), float(raw)
    score = float(engine.passage_score(texts))
    return score, score


def grade_set(engine, texts: list[str], changes: list[dict], cutoff: float) -> Optional[dict]:
    """The passage with several paragraphs replaced at once (``changes``: pos, hash, text), as an offer; None unless
    together they lower the raw score by ``MIN_RAW_GAIN``, the same gate one rewrite has to pass."""
    score0, raw0 = _score_and_raw(engine, texts)
    new = list(texts)
    for c in changes:
        new[c["pos"]] = c["text"]
    score, raw = _score_and_raw(engine, new)
    if not changes or raw > raw0 - MIN_RAW_GAIN:
        return None
    target, target_p = target_for(round(score0, 3), cutoff)
    score = round(score, 3)  # as the passage will show it, so the offer and the meter agree
    reached = score <= target_p if target == "line" else score < target_p
    target_raw = engine.logit_at(target_p) if hasattr(engine, "logit_at") else target_p
    toward = None if raw0 <= target_raw else round(min(1.0, (raw0 - raw) / (raw0 - target_raw)), 2)
    return {"paragraphs": sorted(changes, key=lambda c: c["pos"]), "score": score, "reaches": target if reached else None,
            "toward": toward, "target": target}


def combine(engine, texts: list[str], options: list[tuple[int, str, list[str]]], cutoff: float) -> Optional[dict]:
    """From each paragraph's drafts (``options``: pos, hash, drafts), the smallest set that together takes the passage
    to its target: each paragraph's best helpful draft, added largest gain first until the target is reached. If nothing
    reaches it, every helpful draft together, as long as they pass the gate."""
    raw0 = _score_and_raw(engine, texts)[1]
    best = []
    for pos, h, drafts in options:
        top = None
        for draft in drafts:
            gain = raw0 - _score_and_raw(engine, texts[:pos] + [draft] + texts[pos + 1 :])[1]
            if gain > 0 and (top is None or gain > top[0]):
                top = (gain, {"pos": pos, "hash": h, "text": draft})
        if top:
            best.append(top)
    chosen, offer = [], None
    for _, change in sorted(best, key=lambda b: (-b[0], b[1]["pos"])):
        chosen.append(change)
        offer = grade_set(engine, texts, chosen, cutoff)
        if offer and offer["reaches"]:
            return offer
    return offer


_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_NAME = re.compile(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*")
_OPENS = re.compile(r"(?:^|[.!?:;][\"'”’)]*\s+|[\"“‘(—–-]\s*)$")  # a capital here starts a sentence


def lost_facts(original: str, candidate: str) -> list[str]:
    """Numbers and names in the original that the rewrite no longer has. A name is a run of capitalised words that does
    not open a sentence (an opener is capitalised anyway); "1,200" and "1200" are the same number."""
    have = {n.replace(",", "") for n in _NUMBER.findall(candidate)}
    lost = [n for n in _NUMBER.findall(original) if n.replace(",", "") not in have]
    for m in _NAME.finditer(original):
        if not _OPENS.search(original[: m.start()]) and not re.search(r"\b" + re.escape(m.group()) + r"\b", candidate):
            lost.append(m.group())
    return list(dict.fromkeys(lost))


def vet(original: str, candidate: str, phrase_finder: Optional[Callable[[str], list]]) -> Optional[str]:
    """Why a rewrite is set aside, or None: it drops a number or name, or adds stock phrasing the original lacked."""
    lost = lost_facts(original, candidate)
    if lost:
        return "dropped " + ", ".join(lost[:3])
    if phrase_finder:
        before = Counter(h["phrase"] for h in phrase_finder(original))
        added, labels = Counter(), {}
        for h in phrase_finder(candidate):
            added[h["phrase"]] += 1
            labels[h["phrase"]] = h.get("label", h["phrase"])
        new = [labels[k] for k, n in added.items() if n > before[k]]
        if new:
            return "added " + ", ".join(new[:3])
    return None


def _plain_reason(exc: Exception, rewriter: str) -> str:
    msg = str(exc)
    if "refused the API key" in msg:
        return "Anthropic refused the API key: enter it again in Settings."
    if "cannot reach Ollama" in msg:
        return "The program that writes rewrites on this PC isn't running: start it, then press Try again."
    if "(404)" in msg or "not found" in msg:
        return f"The model {rewriter} isn't installed on this PC: choose another in Settings."
    return f"The rewriter failed: {msg[:160]}"


# ---------------------------------------------------------------- the queue


class RewriteQueue:
    """Prepares rewrites in the background; ``get`` reports what is ready for a paragraph."""

    def __init__(self, engine, completer_factory: Callable[[float], Callable[[str], str]], excerpts: list[str], cache_dir: Path, rewriter: str):
        self.engine, self.factory, self.excerpts, self.rewriter = engine, completer_factory, excerpts, rewriter
        self.cache_dir = Path(cache_dir)
        self.jobs: dict[str, dict] = {}
        self.lock = threading.Condition()
        self._thread: Optional[threading.Thread] = None
        self._busy = False
        self.clock = time.monotonic
        self._batch_start: Optional[float] = None  # when the queue last went from idle to busy
        self._last_elapsed: Optional[float] = None
        self._running_start: Optional[float] = None
        self._per = self._load_timing()  # average seconds per paragraph for this rewriter, kept across sessions
        self.phrase_finder: Optional[Callable[[str], list]] = None  # the marked stock phrases in a text; set by the service
        self.vet = vet  # why a rewrite is set aside, or None
        self.keep_words: Callable[[str], list[str]] = lambda text: []  # words a paragraph needs kept; set by the service
        self.on_request_only = False  # a rewriter that sends text off the PC writes only the paragraphs the author asks for
        self.on_ready: Callable[[str], None] = lambda h: None  # a job finished; set by the service
        self._per_whole = self._load_timing("|passage")  # seconds per paragraph when a whole passage is written at once
        self._running_job: Optional[dict] = None
        self._moves = 0  # how many times something was moved to next in line; the latest ranks first
        self._run = dict(IDLE_RUN)  # Create rewrites for all
        self._report: Optional[str] = None  # how the run ended, until the worker has told the author
        self._awake = False
        # set by the service; both are called from the worker thread only (keep-awake belongs to the thread that asks)
        self.keep_awake: Callable[[bool], None] = lambda on: None
        self.on_run_end: Callable[[str, int, int, str], None] = lambda state, done, total, doc: None

    # ------------------------------------------------------------ public

    def enqueue(self, passages: list[dict], cutoff: float, only_new: bool = False) -> None:
        """Register every paragraph of these passages. Key paragraphs of Strong and Mild passages start; the rest wait.
        With ``only_new`` (a passage scanned again) a paragraph already registered keeps its state: only changed ones are
        new work."""
        with self.lock:
            for p in passages:
                for para in p["paragraphs"]:
                    job = self.jobs.get(para["hash"])
                    if job and (only_new or job["state"] in ("ready", "pending", "running")):
                        if job["state"] == "ready" and job["rewrites"]:  # kept as graded, so the change is seen and they
                            job.update(pos=para["pos"])                  # are graded again (see Api._regrade_if_stale)
                        else:
                            job.update(texts=p["texts"], pos=para["pos"], original=p["score"], cutoff=cutoff)
                        job.update(group=p["group"], window=p["window"])
                        continue
                    auto = p["group"] in ("strong", "mild") and para.get("key") is not False
                    # drafts already on disk are shown whatever the rules: reading them writes and sends nothing
                    cached = self._cache_file(para["hash"]).exists()
                    starts = cached or (auto and not self.on_request_only)
                    self.jobs[para["hash"]] = {
                        "hash": para["hash"], "paragraph": para["text"], "texts": p["texts"], "pos": para["pos"],
                        "original": p["score"], "cutoff": cutoff, "group": p["group"], "window": p["window"],
                        # Weak passages, and paragraphs that do not drive their passage's score, wait to be asked for
                        "state": "pending" if starts else "on_request", "auto": auto, "cached": cached,
                        "rewrites": [], "reason": "", "priority": False,
                    }
            self.lock.notify_all()

    def prioritise(self, h: str) -> bool:
        with self.lock:
            job = self.jobs.get(h)
            if not job:
                return False
            job["priority"] = True
            if job["state"] in ("on_request", "unavailable"):
                job["state"] = "pending"
            self.lock.notify_all()
            return True

    def prioritise_many(self, hashes: list[str]) -> int:
        """Ask for several paragraphs at once (a passage's): they go ahead of background work, in page order. Returns how
        many are now waiting to be written."""
        return sum(self.prioritise(h) for h in hashes if self.jobs.get(h, {}).get("state") not in (None, "ready"))

    def _pending(self, hashes: list[str]) -> list[dict]:
        return [self.jobs[h] for h in dict.fromkeys(hashes) if self.jobs.get(h, {}).get("state") == "pending"]

    def move_offer(self, hashes: list[str]) -> Optional[dict]:
        """Whether moving these paragraphs to next in line would help, and about how long until they would then be
        written (``left`` None until a paragraph has been timed). None when nothing else is ahead of them."""
        with self.lock:
            mine = self._pending(hashes)
            if not mine:
                return None
            wanted, last = {j["hash"] for j in mine}, max(self._rank(j) for j in mine)
            if not any(j["state"] == "pending" and j["hash"] not in wanted and self._units(j) and self._rank(j) < last
                       for j in self.jobs.values()):
                return None
            if self._per is None:
                return {"left": None}
            rest = 0 if self._running_start is None else max(self._seconds(self._running_job) - (self.clock() - self._running_start), 0)
            return {"left": round(rest + sum(self._seconds(j) for j in mine))}

    def move_to_next(self, hashes: list[str]) -> int:
        """Put these waiting paragraphs ahead of everything else not yet started; the latest asked for goes first. Only
        what is already waiting moves, so nothing new is written or sent. Returns how many."""
        with self.lock:
            mine = self._pending(hashes)
            if mine:
                self._moves += 1
                for j in mine:
                    j.update(next=self._moves, priority=True)
                self.lock.notify_all()
            return len(mine)

    @staticmethod
    def passage_key(hashes: list[str]) -> str:
        """The name a whole passage's job and cache go by: its paragraphs, so any edit makes it a new one."""
        return "P-" + hashlib.sha1("|".join(hashes).encode("utf-8")).hexdigest()[:16]

    def has_drafts_on_disk(self, key: str) -> bool:
        return self._cache_file(key).exists()

    def ask_passage(self, key: str, paras: list[dict], texts: list[str], original: float, cutoff: float, group: str = "strong",
                    window: int = 0, cached_only: bool = False) -> None:
        """Queue a rewrite of a whole passage (``paras``: hash, pos, text). Asking again after one that could not be used
        writes a new one. With ``cached_only`` it only reads a draft already on disk."""
        with self.lock:
            job = self.jobs.get(key)
            if job and (cached_only or job["state"] in ("pending", "running")):
                job["priority"] = job["priority"] or not cached_only
                if not cached_only and job["state"] == "pending":
                    self.lock.notify_all()
                return
            cached = self._cache_file(key).exists()
            if cached_only and not cached:
                return
            if job and cached:  # asked again: what is on disk was not good enough
                self._cache_file(key).unlink()
                cached = False
            self.jobs[key] = {
                "kind": "passage", "hash": key, "paras": [dict(p) for p in paras], "texts": list(texts), "original": original,
                "cutoff": cutoff, "group": group, "window": window, "pos": paras[0]["pos"],
                "paragraph": "\n\n".join(p["text"] for p in paras), "state": "pending", "auto": False, "cached": cached,
                "priority": not cached_only, "rewrites": [], "reason": "", "whole": None,
            }
            self.lock.notify_all()

    def whole_seconds(self, n: int) -> Optional[float]:
        """About how long rewriting ``n`` paragraphs in one go takes: from whole passages timed so far, else from the
        paragraph average."""
        per = self._per_whole or self._per
        return None if per is None else round(per * n, 1)

    def rename(self, old: str, new: str, text: str) -> None:
        """A paragraph's text changed by a listed word swap: its job, and any rewrites already written, follow it."""
        with self.lock:
            job = self.jobs.pop(old, None)
            if job is not None:
                job.update(hash=new, paragraph=text)
                self.jobs[new] = job

    def get(self, h: str) -> dict:
        with self.lock:
            per = None if self._per is None else round(self._per, 1)
            job = self.jobs.get(h)
            if not job:
                return {"state": "unknown", "rewrites": [], "reason": "", "refused": [], "running_for": None, "left": None,
                        "seconds_per_paragraph": per, "whole": None, "move": None}
            ahead = sum(self._units(j) for j in self.jobs.values() if j["state"] == "pending" and self._rank(j) < self._rank(job))
            ahead = ahead if job["state"] == "pending" else 0
            in_hand = None if self._running_start is None else self.clock() - self._running_start
            running_for = round(in_hand, 1) if job["state"] == "running" and in_hand is not None else None
            left = None
            if self._per is not None and job["state"] in ("pending", "running"):
                rest = 0 if in_hand is None else max(self._seconds(self._running_job) - in_hand, 0)  # left of the one in hand
                before = sum(self._seconds(j) for j in self.jobs.values() if j["state"] == "pending" and self._rank(j) < self._rank(job))
                left = round(rest if job["state"] == "running" else rest + before + self._seconds(job))
            return {"state": job["state"], "rewrites": list(job["rewrites"]), "reason": job["reason"], "refused": list(job.get("refused", [])),
                    "ahead": ahead, "running_for": running_for, "left": left, "seconds_per_paragraph": per,
                    "whole": job.get("whole"), "move": self.move_offer([h])}

    def drafts(self, h: str) -> list[str]:
        """A paragraph's drafts that passed the vet, whether or not any lowers its passage on its own."""
        with self.lock:
            job = self.jobs.get(h)
            return list(job.get("drafts", [])) if job and job["state"] == "ready" else []

    # ------------------------------------------------------------ Create rewrites for all

    def start_run(self, hashes: list[str], doc: str) -> int:
        """Write every one of these that has no drafts, behind anything the author asks for. Returns how many."""
        with self.lock:
            if self.on_request_only:  # checked here, under the lock: never a whole run for a rewriter that sends text away
                return 0
            if self._run["state"] != "running":
                self._run = dict(IDLE_RUN, doc=doc, started=self.clock())
            n = 0
            for h in dict.fromkeys(hashes):
                job = self.jobs.get(h)
                if not job or job["state"] == "ready" or job.get("cached") or job.get("run"):
                    continue
                job.update(run=True, ran=True)
                if job["state"] in ("on_request", "unavailable"):
                    job["state"] = "pending"
                n += 1
            self._run["total"] += n
            if self._run["total"]:
                self._run["state"] = "running"
            self.lock.notify_all()
            return n

    def _leave_run(self, jobs: list[dict]) -> None:
        """Take paragraphs not yet started out of the run: they wait to be asked for (one asked for stays queued)."""
        for j in jobs:
            if j["state"] == "pending" and not j["priority"]:
                j["state"] = "on_request"
            j.update(run=False, ran=False)

    def _waiting_in_run(self) -> list[dict]:
        return [j for j in self.jobs.values() if j.get("run") and j["state"] == "pending"]

    def stop_run(self, reason: str = "") -> None:
        """Stop: the paragraph in hand finishes, the rest wait to be asked for."""
        with self.lock:
            if self._run["state"] != "running":
                return
            self._run.update(state="stopped", reason=reason, ended=self.clock())
            self._leave_run(self._waiting_in_run())
            self.lock.notify_all()

    def withdraw(self, hashes, doc: str) -> int:
        """These paragraphs of the run's document are gone (edited or deleted): do not spend time on them."""
        with self.lock:
            if self._run["state"] != "running" or doc != self._run["doc"]:
                return 0
            wanted = set(hashes)
            gone = [j for j in self._waiting_in_run() if j["hash"] in wanted]
            for j in gone:
                j["priority"] = False
                j.pop("next", None)
            self._leave_run(gone)
            self._run["total"] -= len(gone)
            self.lock.notify_all()
            return len(gone)

    def withdraw_missing(self, present: set, doc: str) -> int:
        with self.lock:
            return self.withdraw([j["hash"] for j in self._waiting_in_run() if j["hash"] not in present], doc)

    def run_status(self) -> dict:
        with self.lock:
            run, now = self._run, self.clock()
            left = None
            if run["state"] == "running" and self._per is not None:
                waiting = sum(self._seconds(j) for j in self._waiting_in_run())
                in_hand = self._running_job if self._running_job and self._running_job.get("run") else None
                rest = max(self._seconds(in_hand) - (now - self._running_start), 0) if in_hand else 0
                left = round(waiting + rest)
            elapsed = None if run["started"] is None else round((run["ended"] or now) - run["started"], 1)
            return {**{k: run[k] for k in ("state", "done", "total", "doc", "reason")}, "elapsed": elapsed, "left": left}

    def _wake(self, job: dict) -> None:
        """Keep the PC awake while a run's paragraph is written (worker thread)."""
        if job.get("run") and not self._awake:
            self._awake = True
            self.keep_awake(True)

    def _run_finished(self) -> bool:
        return self._run["state"] == "running" and not any(
            j.get("run") and j["state"] in ("pending", "running") for j in self.jobs.values())

    def _needs_settling(self) -> bool:
        return bool(self._report or self._run_finished() or (self._awake and self._run["state"] != "running"))

    def _settle(self) -> None:
        """Notice a finished run, let the PC sleep again and tell the author, once (worker thread)."""
        with self.lock:
            if self._run_finished():
                if self._run["total"]:
                    self._run.update(state="done", ended=self.clock())
                    self._report = "done"
                else:
                    self._run = dict(IDLE_RUN)  # everything in it was withdrawn
            report, self._report = self._report, None
            release = self._awake and self._run["state"] != "running"
            if release:
                self._awake = False
            run = dict(self._run)
        if release:
            self.keep_awake(False)
        if report:
            try:
                self.on_run_end(report, run["done"], run["total"], run["doc"])
            except Exception:  # a notification that cannot be shown costs nothing else
                pass

    def regrade(self, h: str, texts: list[str], pos: int, original: float, cutoff: float) -> None:
        """Grade a paragraph's ready rewrites again against the passage as it is now (another of its paragraphs was
        replaced), so their figures agree with the passage; one that no longer lowers it drops out."""
        with self.lock:
            job = self.jobs.get(h)
            if not job or job["state"] != "ready" or not job["rewrites"]:
                return
            candidates = [r["text"] for r in job["rewrites"]]
        raw = cut_raw = None
        if hasattr(self.engine, "passage_both"):
            raw, cut_raw = self.engine.passage_both(texts)[1], self.engine.logit_at(cutoff)
        found = [qualify(self.engine, texts, pos, c, original, cutoff, raw, cut_raw) for c in candidates]
        rewrites = sorted((f for f in found if f), key=lambda f: f["score"])
        with self.lock:
            job.update(texts=list(texts), pos=pos, original=original, cutoff=cutoff, rewrites=rewrites)
            if not rewrites:
                job["reason"] = "Your other changes already did what these rewrites did; none lowers the passage further."

    def states(self, hashes: list[str]) -> dict:
        """Each paragraph's state, place in the queue and how many rewrites are ready, in one look (no rewrite texts)."""
        with self.lock:
            out = {}
            for h in hashes:
                job = self.jobs.get(h)
                if not job:
                    out[h] = {"state": "unknown", "ahead": 0, "count": 0, "refused": False}
                    continue
                ahead = sum(self._units(j) for j in self.jobs.values() if j["state"] == "pending" and self._rank(j) < self._rank(job)) if job["state"] == "pending" else 0
                out[h] = {"state": job["state"], "ahead": ahead, "count": len(job["rewrites"]), "refused": bool(job.get("refused"))}
            return out

    def counts(self) -> dict:
        with self.lock:
            active = [j for j in self.jobs.values()  # one waiting to be asked for is not being written: not counted
                      if j["state"] != "on_request" and (j["priority"] or j.get("ran") or (j.get("auto", True) and not self.on_request_only))]
            size = lambda j: len(j["paras"]) if j.get("kind") == "passage" else 1
            return {"ready": sum(size(j) for j in active if j["state"] in ("ready", "unavailable")),
                    "total": sum(size(j) for j in active)}

    def timing(self) -> dict:
        """Seconds since this round of rewriting began, the average seconds per paragraph, and how long the
        paragraph in hand has been running; None where not known."""
        with self.lock:
            now = self.clock()
            busy = any(j["state"] in ("pending", "running") for j in self.jobs.values())
            elapsed = now - self._batch_start if busy and self._batch_start is not None else self._last_elapsed
            running = None if self._running_start is None else now - self._running_start
            r = lambda x: None if x is None else round(x, 1)
            return {"elapsed": r(elapsed), "seconds_per_paragraph": r(self._per), "running_for": r(running)}

    def set_rewriter(self, factory, rewriter: str, on_request_only: bool = False) -> None:
        """Switch rewriters: paragraphs not yet done will use the new one. With ``on_request_only`` (a rewriter that sends
        text off the PC) nothing waiting is handed over: every paragraph not yet written waits until the author asks for it,
        and earlier requests made of the old rewriter do not count."""
        with self.lock:
            if on_request_only:
                self.stop_run(TO_CLAUDE)  # nothing waiting is handed to a rewriter that sends text away
            self.factory, self.rewriter, self.on_request_only = factory, rewriter, on_request_only
            self._per, self._per_whole = self._load_timing(), self._load_timing("|passage")
            for j in self.jobs.values():
                if j["state"] not in ("pending", "on_request", "unavailable"):
                    continue
                j["cached"] = self._cache_file(j["hash"]).exists()  # the new rewriter may have its own drafts on disk
                if j["cached"] and j["state"] == "pending":
                    continue
                if on_request_only:
                    j["state"], j["priority"] = "on_request", False
                    j.pop("next", None)
                elif j["state"] == "unavailable" or (j["state"] == "on_request" and j.get("auto", True)):
                    j["state"] = "pending" if (j.get("auto", True) or j["priority"]) else "on_request"
            self.lock.notify_all()

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="rewrites")
            self._thread.start()

    def run_pending(self) -> None:
        """Do every pending job now, in queue order (the worker thread does the same, one at a time)."""
        while True:
            self._settle()
            job = self._take()
            if job is None:
                return
            self._wake(job)
            self._do(job)

    # ------------------------------------------------------------ internals

    @staticmethod
    def _rank(j: dict) -> tuple:
        # drafts on disk first (they take no time), then what was moved to next in line, then what the author asked for
        return (0 if j.get("cached") else 1, -j.get("next", 0), 0 if j["priority"] else 1, GROUP_RANK.get(j["group"], 2), j["window"], j["pos"])

    @staticmethod
    def _units(j: dict) -> int:
        """Paragraphs' worth of writing in a job; none when its drafts are on disk."""
        return 0 if j.get("cached") else len(j["paras"]) if j.get("kind") == "passage" else 1

    def _seconds(self, j: Optional[dict]) -> float:
        """About how long a job's writing takes, once a paragraph has been timed."""
        if j is None or self._per is None:
            return 0
        return self._units(j) * ((self._per_whole or self._per) if j.get("kind") == "passage" else self._per)

    def _take(self) -> Optional[dict]:
        with self.lock:
            pending = [j for j in self.jobs.values() if j["state"] == "pending"]
            if not pending:
                return None
            job = min(pending, key=self._rank)
            job["state"] = "running"
            job.pop("next", None)  # its turn came
            job["factory"], job["rewriter"] = self.factory, self.rewriter  # a switch while it runs does not touch this one
            now = self.clock()
            if self._batch_start is None:
                self._batch_start = now
            self._running_start = now
            self._running_job = job
            return job

    def _loop(self) -> None:
        while True:
            self._settle()
            with self.lock:
                while not any(j["state"] == "pending" for j in self.jobs.values()) and not self._needs_settling():
                    self.lock.wait()
            job = self._take()
            if job:
                self._wake(job)
                self._do(job)

    def _cache_file(self, h: str, rewriter: Optional[str] = None) -> Path:
        tag = hashlib.sha1((rewriter or self.rewriter).encode("utf-8")).hexdigest()[:8]
        return self.cache_dir / f"{h}-{tag}.json"

    def _candidates(self, job: dict) -> list[str]:
        cache = self._cache_file(job["hash"], job.get("rewriter"))
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        prompt = rewrite_prompt(job["paragraph"], self.excerpts, self.keep_words(job["paragraph"]))
        out = []
        for t in TEMPERATURES:
            text = tidy(job.get("factory", self.factory)(t)(prompt)).strip()
            if text and text not in out:
                out.append(text)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(out), encoding="utf-8")
        return out

    def _timing_file(self) -> Path:
        return self.cache_dir / "timing.json"

    def _load_timing(self, kind: str = "") -> Optional[float]:
        try:
            return json.loads(self._timing_file().read_text(encoding="utf-8")).get(self.rewriter + kind)
        except (OSError, ValueError, AttributeError):
            return None

    def _record_time(self, seconds: float, passage: bool = False) -> None:
        was = self._per_whole if passage else self._per
        new = seconds if was is None else 0.7 * was + 0.3 * seconds
        if passage:
            self._per_whole = new
        else:
            self._per = new
        try:
            saved = json.loads(self._timing_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        saved[self.rewriter + ("|passage" if passage else "")] = round(new, 1)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._timing_file().write_text(json.dumps(saved), encoding="utf-8")

    def _do(self, job: dict) -> None:
        cached = self._cache_file(job["hash"], job.get("rewriter")).exists()
        if job.get("cached") and not cached:  # queued only to read the disk: without the drafts it waits to be asked
            with self.lock:
                job.update(state="pending" if job["priority"] or (job.get("auto") and not self.on_request_only) else "on_request",
                           cached=False)
                self._running_start = None
            return
        down = False  # the program that writes is not answering, as against one paragraph going wrong
        try:
            update = self._write_passage(job) if job.get("kind") == "passage" else self._write_paragraph(job)
        except (OllamaError, OSError) as exc:
            update = {"state": "unavailable", "rewrites": [], "drafts": [], "refused": [], "reason": _plain_reason(exc, self.rewriter)}
            down = True
        except Exception as exc:  # one bad paragraph must not stop the queue
            update = {"state": "unavailable", "rewrites": [], "drafts": [], "refused": [], "reason": f"The rewriter failed: {str(exc)[:160]}"}
        with self.lock:
            job.update(update)
            now = self.clock()
            if update["state"] == "ready" and not cached and self._running_start is not None:
                # only real writing counts toward the averages
                n = len(job["paras"]) if job.get("kind") == "passage" else 1
                self._record_time((now - self._running_start) / n, passage=job.get("kind") == "passage")
            self._running_start = self._running_job = None
            if not any(j["state"] in ("pending", "running") for j in self.jobs.values()) and self._batch_start is not None:
                self._last_elapsed, self._batch_start = now - self._batch_start, None
            job["cached"] = False
            if job.get("run"):
                job["run"] = False
                if down and self._run["state"] == "running":  # pause rather than race through the rest failing
                    self._run.update(state="paused", reason=update["reason"], ended=now)
                    self._leave_run(self._waiting_in_run())
                    self._report = "paused"
                elif not down:
                    self._run["done"] += 1
        self.on_ready(job["hash"])

    def _write_passage(self, job: dict) -> dict:
        cache = self._cache_file(job["hash"], job.get("rewriter"))
        if cache.exists():
            reply = json.loads(cache.read_text(encoding="utf-8"))
        else:
            factory = job.get("factory", self.factory)
            prompt = whole_prompt([p["text"] for p in job["paras"]], self.excerpts,
                                  [w for p in job["paras"] for w in self.keep_words(p["text"])])
            reply = getattr(factory, "long", factory)(TEMPERATURES[0])(prompt)  # one long answer: more time than a paragraph
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(reply), encoding="utf-8")
        n, why = len(job["paras"]), ""
        parts = split_paragraphs(reply, n)
        if parts is None:
            why = (f"The rewrite came back as {len(_blocks(reply))} paragraphs instead of {n}, so it can't be placed; try again.")
        else:
            for k, (para, new) in enumerate(zip(job["paras"], parts), 1):
                refused = None if normalise(new) == normalise(para["text"]) else self.vet(para["text"], new, self.phrase_finder)
                if refused:
                    why, parts = f"No usable rewrite of the passage (paragraph {k} {refused}); try again.", None
                    break
        return {"state": "ready", "whole": parts, "reason": why, "rewrites": [], "refused": []}

    def _write_paragraph(self, job: dict) -> dict:
        cands = self._candidates(job)
        raw = cut_raw = None
        texts, original, cutoff = job["texts"], job["original"], job["cutoff"]
        if hasattr(self.engine, "passage_both"):  # judge on the raw score: the shown probability is flat at the top
            raw, cut_raw = self.engine.passage_both(texts)[1], self.engine.logit_at(cutoff)
        kept, refused = [], []
        for c in cands:
            why = self.vet(job["paragraph"], c, self.phrase_finder)
            (refused if why else kept).append(why or c)
        found = [qualify(self.engine, texts, job["pos"], c, original, cutoff, raw, cut_raw) for c in kept]
        rewrites = sorted((f for f in found if f), key=lambda f: f["score"])
        reason = "" if rewrites else "No rewrite scored lower; try the edit below."
        if refused and not rewrites:
            reason = "No usable rewrite (" + "; ".join("one " + r for r in dict.fromkeys(refused)) + "); try the edit below."
        update = {"state": "ready", "rewrites": rewrites, "reason": reason, "refused": list(dict.fromkeys(refused)), "drafts": kept}
        if rewrites:
            update.update(texts=texts, original=original, cutoff=cutoff)  # what they were graded against
        return update
