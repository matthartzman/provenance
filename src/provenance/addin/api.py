"""The JSON API behind the task pane: scan, suggestions, prioritise, replace and settings.

``Api.handle(method, path, query, body)`` returns ``(status, payload)``; errors are ``{"error": "<plain sentence>"}``.
Nothing here sends text off the PC unless the author has switched on the Claude rewriter in Settings.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Optional

from ..aigen import ollama_model_details
from ..remediate import save_ledger
from .core import Engine, para_hash
from .install import ADDIN_HOME
from .keystore import can_store, load_key, save_key
from .mdblock import Refused
from .mdsession import Sessions
from .usage import record_usage, usage_totals
from .alternatives import grade_alternatives, load_alternatives, options_for
from .ledger import DECISIONS, ledger_path, open_ledger, record_decision, record_edit, record_replace, record_undo
from .phrases import find_phrases, phrase_patterns, phrase_table, sentence_span
from .rewrite import (RewriteQueue, _plain_reason, combine, grade_set, own_samples, parse_versions, pick_excerpts, qualify,
                      sentence_prompt)

DEFAULT_REWRITER = "gemma4:latest"
DEFAULT_CLAUDE = "claude-sonnet-5-5"
CLAUDE_NOTICE = ("Claude rewrites a paragraph or sentence only when you click to ask for it; nothing already waiting is "
                 "sent. Each one you ask for (and, if ticked, your style excerpts) is sent to Anthropic and leaves this PC. "
                 "Every request uses API tokens (for the text sent and the text written back), "
                 "billed to your Anthropic account; the add-in counts the tokens each request uses, on this PC only, so "
                 "the cost can be estimated. Text Claude writes is "
                 "AI-written: what you use is recorded in the review log and belongs in your disclosure.")
CLAUDE_MODELS = [  # name, descriptors
    ("claude-haiku-5-5", ["fastest", "lighter", "cheapest"]),
    ("claude-sonnet-5-5", ["fast", "strong"]),
    ("claude-opus-5-5", ["slower", "strongest", "costliest"]),
]
EXPIRED = (410, {"error": "Scan expired; Rescan."})
STALE = "This paragraph changed since the scan; Rescan."
CHANGED_AROUND = ("Your edits elsewhere in this passage changed what this rewrite does: it no longer lowers the score. "
                  "Scan this passage again for rewrites of it as it is now.")
OFFER_CHANGED = "This offer changed since it was shown; look at it again."
SWITCHED_TO_CLAUDE = {"error": "Rewrites were switched to Claude since this was shown, so nothing was sent. Look at the button again.",
                      "rewriter_changed": True}
NOTHING_TO_RECORD = "Nothing to record; Scan again."
NO_GAIN_WHOLE = "Rewriting the whole passage did not lower the passage's score enough, so none is shown."
KEEP_OFFERS = 500  # worked-out passage offers kept, by the text and drafts they were worked out from
NO_SUCH_PAGE = (404, {"error": "That file is not open any more; open it again with Provenance check."})


def ollama_factory(model: str):
    from ..aigen import ollama_completer

    def make(t, timeout=600):
        return ollama_completer(model, temperature=t, timeout=timeout, min_words=1)

    make.long = lambda t: make(t, timeout=1800)  # a whole passage in one answer
    return make


def model_descriptors(name: str, size: float, parameter_size: str) -> list[str]:
    """Plain words for a local model: speed from its size on disk, strength from its parameter count, both on this PC."""
    out = []
    gb = (size or 0) / 1e9
    if gb > 0:
        out.append("fastest" if gb < 3 else "fast" if gb < 6 else "slower" if gb < 9 else "slowest")
    m = re.match(r"([\d.]+)\s*([BM])", parameter_size or "", re.I)
    if m:
        billions = float(m.group(1)) / (1000 if m.group(2).upper() == "M" else 1)
        out.append("weaker" if billions < 4 else "moderate" if billions < 10 else "stronger")
    if "code" in name.lower():
        out.append("made for code, not prose")
    return out


def pick_a_file() -> None:
    """The launcher's file box, in a process of its own: the service has no window."""
    subprocess.Popen([sys.executable, "-m", "provenance.addin.launch"])


def claude_factory(model: str, key: str, on_refused=None, on_usage=None):
    from ..aigen import ClaudeKeyError, claude_http_completer

    def make(t):
        # a rewrite needs little reasoning; the thinking counts toward the cap, so leave room for the text itself
        complete = claude_http_completer(model, key, on_usage=on_usage, max_tokens=4000, effort="low")

        def run(prompt):
            try:
                return complete(prompt)
            except ClaudeKeyError as exc:
                if on_refused:
                    on_refused(exc)
                raise
        return run
    return make


class Api:
    def __init__(self, engine: Engine, queue: RewriteQueue, home: Path = ADDIN_HOME, samples: Optional[list] = None, sources_file: Optional[Path] = None):
        self.engine, self.queue, self.home = engine, queue, Path(home)
        self.samples = samples  # the author's own writing for style excerpts; None while still loading
        self.sources_file = sources_file
        self.lock = threading.RLock()
        self._loader: Optional[threading.Thread] = None
        self.patterns = phrase_patterns()
        self.sessions = Sessions(self.home)  # the Markdown files open in the check page
        self.picker = pick_a_file  # replaced in tests
        queue.keep_words = self.sessions.keep_words
        usual = queue.vet  # then: can the rewrite be written back with the page's links and formatting
        queue.vet = lambda original, candidate, finder: usual(original, candidate, finder) or self.sessions.set_aside(original, candidate)
        queue.phrase_finder = lambda text: find_phrases(text, self.patterns, self.phrases)  # a rewrite may not add these
        self.combos: "OrderedDict[tuple, Optional[dict]]" = OrderedDict()
        self.dirty: "OrderedDict[tuple, frozenset]" = OrderedDict()  # (scan, passage) whose offer is to be worked out
        self.dirty_cond = threading.Condition()
        self.grading = threading.Lock()  # one working-out of offers at a time (see _offers)
        self.sets: dict = {}  # several-paragraph replaces checked and waiting for Word, by token
        queue.on_ready = self._paragraph_ready
        self.phrases: dict = {}  # phrase -> counts in your writing and the AI samples; built with the style examples
        self.alts = load_alternatives()
        self.jobs: dict = {}  # in-context suggestion jobs, by id
        self.model_lister = ollama_model_details  # replaced in tests
        self._api_key: Optional[str] = load_key(self.home)
        self.key_rejected = False
        self.alt_grades: dict = {}  # alternative -> grade from the same samples; ungraded until they load
        self.settings = {
            "rewriter": queue.rewriter,
            "local_rewriter": queue.rewriter,
            "claude_opt_in": False,
            "claude_model": DEFAULT_CLAUDE,
            "send_excerpts_to_claude": False,
            "include_undated": False,
        }

    # ------------------------------------------------------------ dispatch

    def handle(self, method: str, path: str, query: dict, body: dict) -> tuple[int, Optional[dict]]:
        routes = {
            ("POST", "/scan"): self.scan,
            ("POST", "/md/open"): self.md_open,
            ("GET", "/md/read"): self.md_read,
            ("POST", "/md/write"): self.md_write,
            ("POST", "/md/undo"): self.md_undo,
            ("POST", "/md/pick"): self.md_pick,
            ("GET", "/suggestions"): self.suggestions,
            ("GET", "/suggestion-states"): self.suggestion_states,
            ("GET", "/progress"): self.progress,
            ("GET", "/scan-progress"): lambda q: (200, self.engine.scan_progress()),
            ("POST", "/prioritise"): self.prioritise,
            ("POST", "/replace"): self.replace,
            ("POST", "/rescan-passage"): self.rescan_passage,
            ("GET", "/passage-rewrites"): self.passage_rewrites,
            ("POST", "/prioritise-passage"): self.prioritise_passage,
            ("POST", "/next-in-line"): self.next_in_line,
            ("POST", "/rewrite-passage"): self.rewrite_passage,
            ("GET", "/all-status"): self.all_status,
            ("POST", "/create-all"): self.create_all,
            ("POST", "/stop-all"): self.stop_all,
            ("POST", "/replace-set"): self.replace_set,
            ("POST", "/replace-set-done"): self.replace_set_done,
            ("POST", "/decide"): self.decide,
            ("POST", "/phrase-swap"): self.phrase_swap,
            ("POST", "/phrase-suggest"): self.phrase_suggest,
            ("GET", "/phrase-suggest"): self.phrase_poll,
            ("POST", "/phrase-replace"): self.phrase_replace,
            ("GET", "/settings"): self.get_settings,
            ("GET", "/models"): self.models,
            ("POST", "/settings"): self.set_settings,
        }
        fn = routes.get((method, path))
        if fn is None:
            return 404, {"error": "Not found."}
        try:
            return fn(query if method == "GET" else body)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        except Exception as exc:  # the pane shows this; the service keeps running
            return 500, {"error": f"Something went wrong in the service: {str(exc)[:200]}"}

    # ------------------------------------------------------------ routes

    def scan(self, body: dict):
        doc_path = str(body.get("doc_path") or "")
        page = self.sessions.by_path(doc_path)
        if page is not None:  # the check page: the file on disk is the document, whatever was sent
            with page.lock:
                page.reload()
                data, paragraphs = page.docx_bytes(), page.paragraphs()
        else:
            try:
                data = base64.b64decode(body.get("docx_b64") or "", validate=True)
            except (binascii.Error, ValueError):
                raise ValueError("The document did not arrive intact; try Scan again.")
            if not data:
                raise ValueError("No document was sent; try Scan again.")
            paragraphs = [str(p) for p in body.get("paragraphs") or []]
        sensitivity = body.get("sensitivity", "balanced")
        out = self.engine.scan(data, paragraphs, sensitivity, doc_path)
        stored = self.engine.scans[out["scan_id"]]
        stored["word_paragraphs"] = list(paragraphs)  # as Word has them: in-context suggestions work on these
        for p in stored["passages"].values():
            p["first_group"] = p["group"]  # a flagged passage the author took under the line reads Clear
        if self._loader is not None and self._loader.is_alive():  # the first scan after start waits for the style examples (~40 s)
            self.engine.set_scan_phase("finishing")
            waited = self.engine.clock()
            self._loader.join(timeout=120)
            out["timings"]["loading"] = round(self.engine.clock() - waited, 1)
            self.engine.set_scan_phase("done", finished=True)
        with self.lock:
            led, ids = open_ledger(doc_path, stored["report"], stored["flags"], stored["uncertain"], sensitivity, home=self.home)
            stored["ledger_ids"] = ids
            answered = {f["id"]: f["status"] for f in led["flags"] if f["status"] in ("kept", "disclosed")}
            for p in stored["passages"].values():  # an answer given on an earlier scan still stands
                if ids.get(p["id"]) in answered:
                    p["decision"] = answered[ids[p["id"]]]
            for p in out["passages"]:
                if p["id"] in stored["passages"] and "decision" in stored["passages"][p["id"]]:
                    p["decision"] = stored["passages"][p["id"]]["decision"]
            if self.settings["claude_opt_in"] and not self.settings["send_excerpts_to_claude"]:
                self.queue.excerpts = []  # never sent to Anthropic unless the author ticked it
            elif self.samples:
                self.queue.excerpts = pick_excerpts(self.samples, "\n".join(paragraphs), include_undated=self.settings["include_undated"])
            self.queue.enqueue(list(stored["passages"].values()), cutoff=self.engine.threshold(sensitivity))
            # during a run for this document, paragraphs edited or deleted since it started are dropped from it
            self.queue.withdraw_missing({para_hash(t) for t in paragraphs} | {x["hash"] for p in stored["passages"].values()
                                                                             for x in p["paragraphs"]}, doc_path)
            for p in stored["passages"].values():
                self._load_whole(stored, p)
        out["phrases"] = [hit for i, text in enumerate(paragraphs) for hit in self._hints(text, word_index=i)]
        out["phrases_ready"] = bool(self.phrases)
        out["rewrites_on_request"] = self.queue.on_request_only  # Claude: nothing is written (or sent) until asked
        out["suggestions"] = self.queue.counts()
        out["rewriter"] = self.queue.rewriter
        out["excerpts_ready"] = self.samples is not None
        flag = self.engine.threshold(sensitivity)
        out["thresholds"] = {"strong": self.engine.threshold("strict"), "flag": flag, "weak": 0.5 * flag}  # where the groups are cut, for the meter
        return 200, out

    # ------------------------------------------------------------ the check page's files

    def md_open(self, body: dict):
        if not secrets.compare_digest(str(body.get("token") or "").encode("utf-8"), self.sessions.token.encode("utf-8")):
            return 403, {"error": "Open files with the Provenance check icon."}
        return 200, {"doc": self.sessions.open(str(body.get("path") or ""))}

    def _page(self, doc: str):
        file = self.sessions.get(doc)
        return 200, {**file.view(), "doc": doc, "can_undo": self.sessions.can_undo(doc)}

    def md_read(self, q: dict):
        file = self.sessions.get(q.get("doc", ""))
        if file is None:
            return NO_SUCH_PAGE
        file.reload()
        return self._page(q["doc"])

    def md_write(self, body: dict):
        doc, index = str(body.get("doc") or ""), body.get("index")
        if self.sessions.get(doc) is None:
            return NO_SUCH_PAGE
        if not isinstance(index, int):
            raise ValueError("Which paragraph to change was not said.")
        try:
            self.sessions.write(doc, index, str(body.get("expect") or ""), str(body.get("text") or ""), str(body.get("group") or ""))
        except Refused as exc:
            return 409, {"error": str(exc)}
        return self._page(doc)

    def md_undo(self, body: dict):
        doc = str(body.get("doc") or "")
        file = self.sessions.get(doc)
        if file is None:
            return NO_SUCH_PAGE
        try:
            undone = self.sessions.undo(doc)
        except Refused as exc:
            return 409, {"error": str(exc)}
        with self.lock:
            path = ledger_path(str(file.path), self.home)
            if path.exists():
                from ..remediate import load_ledger

                led = load_ledger(path)
                for before, after in undone:
                    record_undo(led, before, after)
                save_ledger(led, path)
        return self._page(doc)

    def md_pick(self, body: dict):
        self.picker()
        return 204, None

    def _cannot_write(self, stored: dict, changes: list[tuple[str, str]]) -> Optional[tuple[int, dict]]:
        """For a page: the refusal if any (old text, new text) could not be written, asked before anything is recorded."""
        page = self.sessions.by_path(stored["doc_path"])
        if page is None:
            return None
        try:
            for old, new in changes:
                page.preview(old, new)
        except Refused as exc:
            return 409, {"error": str(exc)}
        return None

    def _hints(self, text: str, **place) -> list[dict]:
        """The stock phrases marked in one paragraph, each with its listed options; ``place`` says where the paragraph is."""
        return [{**hit, **place, "hash": para_hash(text),
                 "alternatives": options_for(text[hit["start"]: hit["start"] + hit["length"]], hit["phrase"], self.alts, self.alt_grades,
                                             paragraph=text, start=hit["start"])}
                for hit in find_phrases(text, self.patterns, self.phrases)]

    def _passage_for(self, stored: dict, h: str):
        for p in stored["passages"].values():
            for para in p["paragraphs"]:
                if para["hash"] == h:
                    return p, para
        return None, None

    def suggestions(self, q: dict):
        stored = self.engine.scans.get(q.get("scan_id", ""))
        if stored is None:
            return EXPIRED
        p, para = self._passage_for(stored, q.get("hash", ""))
        if p is None:
            return 404, {"error": "That paragraph is not in this scan; Rescan."}
        self._regrade_if_stale(stored, p, para)
        r = self.queue.get(para["hash"])
        return 200, {**r, "passage_id": p["id"], "group": p["group"], "score": p["score"], "ratio": p["ratio"],
                     "ratio_floored": p["ratio_floored"], "reasons": p["reasons"], "tip": p["tip"],
                     "cutoff": self.engine.threshold(stored["sensitivity"]), "rewriter": self.queue.rewriter,
                     "sends_text": self.queue.on_request_only}

    def suggestion_states(self, q: dict):
        """Every paragraph of the scan in one answer, for the status on each list item."""
        stored = self.engine.scans.get(q.get("scan_id", ""))
        if stored is None:
            return EXPIRED
        hashes, ready, combining = [], {}, False
        dismissed = self._dismissed(q)
        for pid, p in stored["passages"].items():
            for para in p["paragraphs"]:
                self._regrade_if_stale(stored, p, para)  # so a badge never counts a rewrite that no longer helps
                hashes.append(para["hash"])
            job = self._offer_job(stored, p, dismissed)
            if job is None:
                continue
            if job[0] in self.combos:  # a poll never scores: it reports what has been worked out and asks for the rest
                if any(self.combos[job[0]].values()):
                    ready[pid] = "ready"
            else:
                self._want_offer(q["scan_id"], pid, dismissed)
                combining = True
        return 200, {"states": self.queue.states(hashes), "passages": ready, "combining": combining,
                     "sends_text": self.queue.on_request_only}

    # ------------------------------------------------------------ rewrites for a whole passage

    @staticmethod
    def _dismissed(request: dict) -> frozenset:
        """Paragraphs the author set aside in the pane (a list, or comma-separated in a query): offers leave them alone."""
        given = request.get("dismissed") or []
        return frozenset(given.split(",") if isinstance(given, str) else given)

    @staticmethod
    def _open(p: dict) -> bool:
        """A passage still waiting for the author: no answer yet, and not already reading Clear."""
        cleared = p["group"] == "cleared" or (p.get("first_group") in ("strong", "mild") and p["group"] == "weak")
        return not p.get("decision") and not cleared

    def _offerable(self, p: dict) -> bool:
        """Whether a passage gets rewrites of its own: still open, and of several paragraphs."""
        return len(p["paragraphs"]) >= 2 and self._open(p)

    @staticmethod
    def _edited(p: dict, x: dict) -> bool:
        """Changed in Word since it was scanned (a Replace beside it saw the new text): its drafts are for the old text,
        and Word would refuse to swap it."""
        return para_hash(p["texts"][x["pos"]]) != x["hash"]

    def _members(self, p: dict, dismissed: frozenset) -> list[dict]:
        """The paragraphs a passage rewrite may change, in page order."""
        return [x for x in p["paragraphs"] if not x.get("replaced") and x["hash"] not in dismissed and not self._edited(p, x)]

    def _offer_job(self, stored: dict, p: dict, dismissed: frozenset):
        """What a passage's offers are worked out from: (the key they are kept under, texts, drafts by paragraph, the
        whole-passage rewrite's changes, cut-off), or None while there is nothing to work them out from."""
        if not self._offerable(p):
            return None
        options = [(x["pos"], x["hash"], self.queue.drafts(x["hash"])) for x in self._members(p, dismissed)]
        options = [(pos, h, d) for pos, h, d in options if d]
        parts = self.queue.get(self._whole_key(p))["whole"] or []
        changes = [{"pos": x["pos"], "hash": x["hash"], "text": new} for x, new in zip(p["paragraphs"], parts)
                   if para_hash(new) != x["hash"] and x["hash"] not in dismissed  # one returned unchanged is left alone
                   and not self._edited(p, x)]
        if not options and not changes:
            return None
        cutoff = self.engine.threshold(stored["sensitivity"])
        texts = list(p["texts"])
        key = (tuple(texts), cutoff, tuple((pos, h, tuple(d)) for pos, h, d in options),
               tuple((c["pos"], c["hash"], c["text"]) for c in changes))
        return key, texts, options, changes, cutoff

    def _offers(self, stored: dict, p: dict, dismissed: frozenset) -> dict:
        """{"combo": the offer from the paragraphs' drafts, "whole": the offer from the whole-passage rewrite}."""
        job = self._offer_job(stored, p, dismissed)
        if job is None:
            return {"combo": None, "whole": None}
        key, texts, options, changes, cutoff = job
        found = self.combos.get(key)
        if found is None:
            with self.grading:  # minutes of scoring for a long passage: a second ask waits for the first's answer
                found = self.combos.get(key)
                if found is None:
                    found = {"combo": combine(self.engine, texts, options, cutoff),
                             "whole": grade_set(self.engine, texts, changes, cutoff) if changes else None}
                    self._keep(key, found)
        return found

    def _keep(self, key: tuple, found: dict) -> None:
        with self.dirty_cond:
            self.combos[key] = found
            while len(self.combos) > KEEP_OFFERS:
                self.combos.popitem(last=False)

    def _whole_key(self, p: dict) -> str:
        return self.queue.passage_key([x["hash"] for x in p["paragraphs"]])

    def _ask_whole(self, stored: dict, p: dict, cached_only: bool = False) -> None:
        self.queue.ask_passage(self._whole_key(p), [{"hash": x["hash"], "pos": x["pos"], "text": p["texts"][x["pos"]]}
                                                    for x in p["paragraphs"]], p["texts"], p["score"],
                               self.engine.threshold(stored["sensitivity"]), group=p["group"], window=p["window"],
                               cached_only=cached_only)

    def _load_whole(self, stored: dict, p: dict) -> None:
        """A whole-passage rewrite on disk from an earlier session is picked up: nothing is written or sent."""
        if self._offerable(p) and self.queue.has_drafts_on_disk(self._whole_key(p)):
            self._ask_whole(stored, p, cached_only=True)

    def _whole_state(self, stored: dict, p: dict, dismissed: frozenset) -> Optional[dict]:
        if not self._offerable(p):
            return None
        got = self.queue.get(self._whole_key(p))
        if got["state"] in ("unknown", "on_request"):
            return None
        offer = self._offers(stored, p, dismissed)["whole"] if got["state"] == "ready" else None
        reason = got["reason"] or (NO_GAIN_WHOLE if got["state"] == "ready" and offer is None else "")
        return {"state": got["state"], "reason": reason, "offer": offer, "ahead": got.get("ahead", 0),
                "running_for": got["running_for"], "left": got["left"], "move": got["move"]}

    def rewrite_passage(self, body: dict):
        """Ask for the whole passage rewritten in one go: every paragraph of it goes to the rewriter together."""
        stored, p, error = self._passage(body)
        if error:
            return error
        if not self._offerable(p):
            return 409, {"error": OFFER_CHANGED}
        with self.queue.lock:
            if self._switched_since_shown(body):
                return 409, dict(SWITCHED_TO_CLAUDE)
            self._ask_whole(stored, p)
        return 200, {"queued": True}

    def _want_offer(self, scan_id: str, passage_id: str, dismissed: frozenset = frozenset()) -> None:
        with self.dirty_cond:
            self.dirty[(scan_id, passage_id)] = dismissed
            self.dirty_cond.notify_all()

    def _paragraph_ready(self, key: str) -> None:
        """A paragraph (or passage) was written: work out the offers of the passages holding it, ready for the next look."""
        for scan_id, stored in list(self.engine.scans.items())[-1:]:
            for pid, p in list(stored["passages"].items()):
                if any(x["hash"] == key for x in p["paragraphs"]) or (key.startswith("P-") and key == self._whole_key(p)):
                    self._want_offer(scan_id, pid)

    def combine_pending(self) -> None:
        """Work out every offer waiting to be (the background thread does the same)."""
        while True:
            with self.dirty_cond:
                if not self.dirty:
                    return
                (scan_id, pid), dismissed = self.dirty.popitem(last=False)
            job = None
            try:
                stored = self.engine.scans.get(scan_id)
                p = stored and stored["passages"].get(pid)
                if p:
                    job = self._offer_job(stored, p, dismissed)
                    self._offers(stored, p, dismissed)
            except Exception:  # an offer that cannot be worked out only costs a badge; opening the passage says why
                if job:
                    self._keep(job[0], {"combo": None, "whole": None})  # not asked for again: the pane stops waiting

    def start(self) -> None:
        def loop():
            while True:
                with self.dirty_cond:
                    while not self.dirty:
                        self.dirty_cond.wait()
                self.combine_pending()

        threading.Thread(target=loop, daemon=True, name="passage-offers").start()

    def _passage(self, request: dict):
        """(stored scan, passage, None), or (None, None, the error answer)."""
        stored = self.engine.scans.get(request.get("scan_id", ""))
        if stored is None:
            return None, None, EXPIRED
        p = stored["passages"].get(request.get("passage_id", ""))
        if p is None:
            return None, None, (404, {"error": "That passage is not in this scan; Rescan."})
        return stored, p, None

    def passage_rewrites(self, q: dict):
        """A passage's own rewrites: how much is written, what is still to ask for, and the offer from the drafts so far."""
        stored, p, error = self._passage(q)
        if error:
            return error
        dismissed = self._dismissed(q)
        members = self._members(p, dismissed) if self._offerable(p) else []
        got = [(x["hash"], self.queue.get(x["hash"])) for x in members]
        return 200, {"written": sum(r["state"] == "ready" for _, r in got), "total": len(members),
                     "to_write": [h for h, r in got if r["state"] in ("on_request", "unavailable")],
                     "busy": self._busy(p, got), "combo": self._offers(stored, p, dismissed)["combo"],
                     "whole": self._whole_state(stored, p, dismissed), "whole_seconds": self.queue.whole_seconds(len(p["paragraphs"])),
                     "seconds_per_paragraph": self.queue.timing()["seconds_per_paragraph"],
                     "sends_text": self.queue.on_request_only}

    def _busy(self, p: dict, got: list[tuple]) -> Optional[dict]:
        """The passage's wait, from its paragraphs being written or queued: when the last of them will be done."""
        waiting = [r for _, r in got if r["state"] in ("pending", "running")]
        if not waiting:
            return None
        running = next((r for r in waiting if r["state"] == "running"), None)
        left = [r["left"] for r in waiting]
        return {"state": "running" if running else "pending", "ahead": min(r.get("ahead") or 0 for r in waiting),
                "move": self.queue.move_offer([h for h, _ in got]),
                "running_for": running["running_for"] if running else None,
                "left": None if any(x is None for x in left) else max(left),
                "elapsed": round(self.queue.clock() - p["asked_at"], 1) if "asked_at" in p else self.queue.timing()["elapsed"]}

    def prioritise_passage(self, body: dict):
        """Ask for every paragraph of the passage that has no drafts yet, together, in page order."""
        stored, p, error = self._passage(body)
        if error:
            return error
        with self.queue.lock:
            if self._switched_since_shown(body):
                return 409, dict(SWITCHED_TO_CLAUDE)
            queued = self.queue.prioritise_many([x["hash"] for x in self._members(p, self._dismissed(body))])
        if queued:
            p["asked_at"] = self.queue.clock()
        return 200, {"queued": queued}

    def next_in_line(self, body: dict):
        """Move what is already waiting (a paragraph, a passage's paragraphs, or its whole-passage rewrite) up."""
        if "hash" in body:
            stored = self.engine.scans.get(body.get("scan_id", ""))
            if stored is None:
                return EXPIRED
            if self._passage_for(stored, body["hash"])[0] is None:
                return 404, {"error": "That paragraph is not in this scan; Rescan."}
            hashes = [body["hash"]]
        else:
            stored, p, error = self._passage(body)
            if error:
                return error
            hashes = [self._whole_key(p)] if body.get("whole") else [x["hash"] for x in self._members(p, self._dismissed(body))]
        return 200, {"moved": self.queue.move_to_next(hashes)}

    def replace_set(self, body: dict):
        """Check a several-paragraph replace before Word makes it: the offer is still the one shown, none of its
        paragraphs changed, and it still helps the passage as it is now. Nothing is changed or recorded here."""
        stored, p, error = self._passage(body)
        if error:
            return error
        if not stored["doc_path"]:
            raise ValueError("Save the document first, so the review log knows which file the replacement belongs to.")
        dismissed = self._dismissed(body)
        expect = [str(h) for h in body.get("expect") or []]
        sent = body.get("passage_now") or {}
        by_hash = {x["hash"]: x for x in p["paragraphs"]}
        for h in expect:  # every paragraph to be swapped is exactly as scanned, or none is
            para = by_hash.get(h)
            if para is None or str(para["pos"]) not in sent or para_hash(str(sent[str(para["pos"])])) != h:
                return 409, {"error": STALE}
        offer = self._offers(stored, p, dismissed)["whole" if body.get("source") == "whole" else "combo"]
        shown = body.get("drafts")
        if (not offer or [c["hash"] for c in offer["paragraphs"]] != expect
                or (shown is not None and [c["text"] for c in offer["paragraphs"]] != shown)):
            return 409, {"error": OFFER_CHANGED}
        cutoff = self.engine.threshold(stored["sensitivity"])
        now = self._now_texts(p, sent)
        if now != p["texts"] and grade_set(self.engine, now, offer["paragraphs"], cutoff) is None:
            return 409, {"error": CHANGED_AROUND, "rescan_passage": True}
        refusal = self._cannot_write(stored, [(str(sent[str(by_hash[c["hash"]]["pos"])]), c["text"]) for c in offer["paragraphs"]])
        if refusal:
            return refusal
        token = secrets.token_hex(8)
        with self.lock:
            for old in [k for k, v in self.sets.items() if time.monotonic() - v["at"] > 600]:
                del self.sets[old]
            self.sets[token] = {"at": time.monotonic(), "scan_id": body["scan_id"], "passage_id": p["id"], "now": now,
                                "changes": offer["paragraphs"]}
        return 200, {"token": token, "paragraphs": [{"hash": c["hash"], "text": c["text"]} for c in offer["paragraphs"]]}

    def replace_set_done(self, body: dict):
        """Word has swapped every paragraph of a checked set: record each in the review log and update the passage."""
        stored, p, error = self._passage(body)
        if error:
            return error
        with self.lock:
            entry = self.sets.get(body.get("token", ""))
            if not entry or (entry["scan_id"], entry["passage_id"]) != (body["scan_id"], p["id"]) or time.monotonic() - entry["at"] > 600:
                return 409, {"error": NOTHING_TO_RECORD}
        now, changes = entry["now"], entry["changes"]
        before = round(self.engine.passage_score(now), 3)
        texts, score, group, progress = self._rescore(stored, p, now, {c["pos"]: c["text"] for c in changes})
        with self.lock:
            if self.sets.pop(body["token"], None) is None:
                return 409, {"error": NOTHING_TO_RECORD}
            path = ledger_path(stored["doc_path"], self.home)
            from ..remediate import load_ledger

            led = load_ledger(path)
            ledger_id = stored.get("ledger_ids", {}).get(p["id"], p["id"])
            for c in changes:
                record_replace(led, ledger_id, c["hash"], para_hash(c["text"]), self.queue.rewriter, before, score,
                               words=len(c["text"].split()))
            save_ledger(led, path)
            p["texts"], p["score"], p["group"], p["progress"] = texts, score, group or "cleared", progress
            done = []
            for c in changes:
                para = next(x for x in p["paragraphs"] if x["pos"] == c["pos"])
                para.update(text=c["text"], hash=para_hash(c["text"]), replaced=True)
                done.append({"hash": c["hash"], "new_hash": para["hash"], "text": c["text"]})
        return 200, {"score": score, "group": group, "progress": progress,
                     "clears": score <= self.engine.threshold(stored["sensitivity"]), "paragraphs": done, "ledger_id": ledger_id}

    def _regrade_if_stale(self, stored: dict, p: dict, para: dict):
        """Another paragraph of this passage was replaced since its rewrites were graded: grade them against it now
        (once: the job then holds the passage's new texts)."""
        job = self.queue.jobs.get(para["hash"])
        cutoff = self.engine.threshold(stored["sensitivity"])
        if job and job["state"] == "ready" and job["rewrites"] and (job["texts"] != p["texts"] or job["cutoff"] != cutoff):
            self.queue.regrade(para["hash"], p["texts"], para["pos"], p["score"], cutoff)

    def progress(self, q: dict):
        return 200, {**self.queue.counts(), **self.queue.timing(), "rewriter": self.queue.rewriter}

    def _switched_since_shown(self, body: dict) -> bool:
        """The button this came from said the text stays on this PC (``leaves_pc`` false), and Claude has been chosen
        since: a second pane, or one drawn before the switch. Call with the queue's lock held."""
        return self.queue.on_request_only and body.get("leaves_pc") is False

    def prioritise(self, body: dict):
        stored = self.engine.scans.get(body.get("scan_id", ""))
        if stored is None:
            return EXPIRED
        with self.queue.lock:
            if self._switched_since_shown(body):
                return 409, dict(SWITCHED_TO_CLAUDE)
            if not self.queue.prioritise(body.get("hash", "")):
                return 404, {"error": "That paragraph is not in this scan; Rescan."}
        return 204, None

    def replace(self, body: dict):
        stored = self.engine.scans.get(body.get("scan_id", ""))
        if stored is None:
            return EXPIRED
        p = stored["passages"].get(body.get("passage_id", ""))
        para = next((x for x in (p or {}).get("paragraphs", []) if x["hash"] == body.get("hash")), None)
        if p is None or para is None:
            return 404, {"error": "That paragraph is not in this scan; Rescan."}
        if not stored["doc_path"]:
            raise ValueError("Save the document first, so the review log knows which file the replacement belongs to.")
        rewrites = self.queue.get(para["hash"])["rewrites"]
        i = body.get("rewrite_index")
        if not isinstance(i, int) or not 0 <= i < len(rewrites):
            raise ValueError("That suggestion is no longer available; pick another or Rescan.")
        text = rewrites[i]["text"]
        if para_hash(text) == para["hash"]:  # a second click on the same suggestion: nothing to swap, nothing to log
            return 409, {"error": "That suggestion is already in place."}
        # Word's own card may already have put the suggestion in: then the paragraph must hold exactly that text
        expected = para_hash(text) if body.get("applied") else para["hash"]
        if para_hash(str(body.get("current_text", ""))) != expected:
            return 409, {"error": STALE}
        refusal = None if body.get("applied") else self._cannot_write(stored, [(str(body["current_text"]), text)])
        if refusal:
            return refusal
        cutoff = self.engine.threshold(stored["sensitivity"])
        now = self._now_texts(p, body.get("passage_now"), skip={para["pos"]})  # current_text speaks for the target
        score_before = p["score"]
        if now != p["texts"]:  # other paragraphs were edited in Word: does this rewrite still help the passage as it is?
            raw = cut_raw = None
            if hasattr(self.engine, "passage_both"):
                score_before, raw = self.engine.passage_both(now)
                cut_raw = self.engine.logit_at(cutoff)
            else:
                score_before = self.engine.passage_score(now)
            score_before = round(score_before, 3)
            if qualify(self.engine, now, para["pos"], text, score_before, cutoff, raw, cut_raw) is None:
                return 409, {"error": CHANGED_AROUND, "rescan_passage": True}
        if body.get("check"):  # the pane asks first, and records only once Word has made the change
            return 200, {"text": text}
        texts, score, group, progress = self._rescore(stored, p, now, {para["pos"]: text})
        before = para["hash"]
        with self.lock:
            path = ledger_path(stored["doc_path"], self.home)
            from ..remediate import load_ledger

            led = load_ledger(path)
            ledger_id = stored.get("ledger_ids", {}).get(p["id"], p["id"])
            record_replace(led, ledger_id, before, para_hash(text), self.queue.rewriter, score_before, score, words=len(text.split()))
            save_ledger(led, path)
            p["texts"], p["score"], p["group"], p["progress"] = texts, score, group or "cleared", progress
            para["text"], para["hash"], para["replaced"] = text, para_hash(text), True
        return 200, {"text": text, "score": score, "clears": score <= cutoff, "group": group, "new_hash": para["hash"],
                     "ledger_id": ledger_id, "progress": progress}

    @staticmethod
    def _now_texts(p: dict, now: Optional[dict], skip=frozenset()) -> list[str]:
        """The passage's texts as Word has them now: ``now`` maps a paragraph's place in the passage to its text. A place
        not sent, or whose text only differs in spacing, keeps the scanned text."""
        texts = list(p["texts"])
        for key, text in (now or {}).items():
            pos = int(key)
            if 0 <= pos < len(texts) and pos not in skip and para_hash(str(text)) != para_hash(texts[pos]):
                texts[pos] = str(text)
        return texts

    def _rescore(self, stored: dict, p: dict, base: list[str], changes: dict):
        """The passage ``base`` with ``changes`` (place -> new text) put in: its texts, score, group (None once below half
        the cut-off) and how far it has moved toward the cut-off since it was first changed, measured on the raw score (the
        shown score is flat near the top)."""
        cutoff = self.engine.threshold(stored["sensitivity"])
        progress = None
        if hasattr(self.engine, "passage_both"):
            start = p.setdefault("start_raw", self.engine.passage_both(p["texts"])[1])  # where the passage began
        texts = list(base)
        for pos, text in changes.items():
            texts[pos] = text
        if hasattr(self.engine, "passage_both"):
            score, raw = self.engine.passage_both(texts)
            cut = self.engine.logit_at(cutoff)
            if start > cut:
                progress = round(min(1.0, max(0.0, (start - raw) / (start - cut))), 2)
        else:
            score = self.engine.passage_score(texts)
        score = round(score, 3)
        group = "strong" if score > self.engine.threshold("strict") else "mild" if score > cutoff else "weak" if score >= 0.5 * cutoff else None
        return texts, score, group, progress

    def rescan_passage(self, body: dict):
        """One passage scored again as Word has it now: its group and which paragraphs drive it. Rewrites of unchanged
        paragraphs are kept (and graded again); changed paragraphs are queued as on a scan. The passage keeps its
        boundaries, and nothing goes in the review log: the author's own edits are not replacements."""
        stored = self.engine.scans.get(body.get("scan_id", ""))
        if stored is None:
            return EXPIRED
        p = stored["passages"].get(body.get("passage_id", ""))
        if p is None:
            return 404, {"error": "That passage is not in this scan; Rescan."}
        now = self._now_texts(p, body.get("passage_now"))
        texts, score, group, progress = self._rescore(stored, p, now, {})
        words = stored.get("word_paragraphs") or []
        old_hashes = []
        with self.lock:
            p["texts"], p["score"], p["group"], p["progress"] = texts, score, group or "cleared", progress
            p["reasons"], p["tip"] = [], ""  # they described the text as it was
            ratio = self.engine.cal.ratio_for(score) if hasattr(self.engine.cal, "ratio_for") else None
            p["ratio"], p["ratio_floored"] = (ratio[0], ratio[1]) if ratio else (None, False)
            for para in p["paragraphs"]:
                old_hashes.append(para["hash"])
                text = texts[para["pos"]]
                if para_hash(text) != para["hash"]:
                    para.update(text=text, hash=para_hash(text), replaced=False)
                    if 0 <= para["word_index"] < len(words):
                        words[para["word_index"]] = text  # phrase suggestions work on these
        self.engine.pinpoint_one(p, stored["sensitivity"])
        self.queue.withdraw(set(old_hashes) - {x["hash"] for x in p["paragraphs"]}, stored["doc_path"])
        self.queue.enqueue([p], cutoff=self.engine.threshold(stored["sensitivity"]), only_new=True)
        return 200, {
            "passage": {
                **{k: p[k] for k in ("id", "group", "score", "ratio", "ratio_floored", "progress", "spread", "reasons", "tip")},
                "paragraphs": [{"old_hash": old, "hash": x["hash"], "text": x["text"], "pos": x["pos"], "key": x["key"],
                                "drop": x["drop"], "toward": x["toward"], "replaced": bool(x.get("replaced"))}
                               for old, x in zip(old_hashes, p["paragraphs"])],
            },
            "phrases": [hit for x in p["paragraphs"] for hit in self._hints(x["text"], pos=x["pos"])],
        }

    # ------------------------------------------------------------ Create rewrites for all

    def _unwritten(self, stored: dict) -> list[str]:
        """Every paragraph of the scan's open passages with no drafts yet, in memory or on disk."""
        hashes = [x["hash"] for p in stored["passages"].values() if self._open(p) for x in p["paragraphs"] if not x.get("replaced")]
        return [h for h in dict.fromkeys(hashes)
                if self.queue.get(h)["state"] != "ready" and not self.queue.has_drafts_on_disk(h)]

    def all_status(self, q: dict):
        stored = self.engine.scans.get(q.get("scan_id", ""))
        if stored is None:
            return EXPIRED
        n = len(self._unwritten(stored))
        return 200, {"to_write": n, "offered": bool(n) and not self.queue.on_request_only,
                     "seconds_per_paragraph": self.queue.timing()["seconds_per_paragraph"], "run": self.queue.run_status()}

    def create_all(self, body: dict):
        """Write rewrites for every flagged paragraph, in the background. Never with a rewriter that sends text away."""
        stored = self.engine.scans.get(body.get("scan_id", ""))
        if stored is None:
            return EXPIRED
        refused = "Create rewrites for all works only with the rewriter on this PC."
        if self.queue.on_request_only:
            raise ValueError(refused)
        self.queue.start_run(self._unwritten(stored), stored["doc_path"])  # which refuses too, if Claude was just chosen
        if self.queue.on_request_only:
            raise ValueError(refused)
        return 200, self.queue.run_status()

    def stop_all(self, body: dict):
        self.queue.stop_run()
        return 200, self.queue.run_status()

    # ------------------------------------------------------------ in-context suggestions for a phrase hint

    def _passage_holding(self, stored: dict, word_index: int):
        for p in stored["passages"].values():
            for para in p["paragraphs"]:
                if para.get("word_index") == word_index:
                    return p, para
        return None, None

    def phrase_swap(self, body: dict):
        """The panel put one of a phrase's listed options into Word. Not logged (a listed word is not AI-written text),
        but the scan follows the new text so Replace and in-context suggestions still accept the paragraph."""
        stored = self.engine.scans.get(body.get("scan_id", ""))
        if stored is None:
            return EXPIRED
        words = stored.get("word_paragraphs") or []
        i = body.get("word_index")
        if not isinstance(i, int) or not 0 <= i < len(words) or para_hash(words[i]) != body.get("hash"):
            return 409, {"error": STALE}
        old = words[i]
        start, length, text = int(body.get("start") or 0), int(body.get("length") or 0), str(body.get("text", ""))
        if not 0 <= start <= start + length <= len(old):
            raise ValueError("Those words are not in the paragraph; Rescan.")
        listed = options_for(old[start: start + length], str(body.get("phrase") or ""), self.alts, self.alt_grades, paragraph=old, start=start)
        # punctuation alone (an em dash's options, whose list depends on the dashes around it) cannot be AI-written text
        if text not in [a["text"] for a in listed] and any(c.isalnum() for c in text):
            raise ValueError("Only a listed option can be swapped in here.")
        now = old[:start] + text + old[start + length:]
        before, after = para_hash(old), para_hash(now)
        with self.lock:
            words[i] = now
            for p in stored["passages"].values():
                for para in p["paragraphs"]:
                    if para.get("word_index") == i and para["hash"] == before:
                        para["text"], para["hash"] = now, after
                        p["texts"][para["pos"]] = now
            self.queue.rename(before, after, now)
        return 200, {"paragraph": now, "new_hash": after}

    def phrase_suggest(self, body: dict):
        """Start writing three versions of the sentence holding a marked phrase; poll with GET."""
        stored = self.engine.scans.get(body.get("scan_id", ""))
        if stored is None:
            return EXPIRED
        words = stored.get("word_paragraphs") or []
        i = body.get("word_index")
        if not isinstance(i, int) or not 0 <= i < len(words) or para_hash(words[i]) != body.get("hash"):
            return 409, {"error": STALE}
        text = words[i]
        start, length = int(body.get("start") or 0), int(body.get("length") or 0)
        s, e = sentence_span(text, start, start + length)
        job = {"id": secrets.token_hex(8), "state": "running", "started": time.monotonic(), "scan_id": body["scan_id"],
               "word_index": i, "hash": body["hash"], "paragraph": text, "span": (s, e), "sentence": text[s:e],
               "phrase": str(body.get("phrase") or ""), "matched": text[start: start + length], "versions": [], "reason": ""}
        with self.queue.lock:
            if self._switched_since_shown(body):
                return 409, dict(SWITCHED_TO_CLAUDE)
            factory = self.queue.factory  # the rewriter that was just checked writes it, whatever is chosen next
        with self.lock:
            for old in [k for k, j in self.jobs.items() if job["started"] - j["started"] > 3600]:
                del self.jobs[old]  # an hour old: the panel has long moved on
            self.jobs[job["id"]] = job
        threading.Thread(target=self._write_versions, args=(job, stored, factory), daemon=True, name="phrase-suggest").start()
        return 200, {"job": job["id"]}

    def _write_versions(self, job: dict, stored: dict, factory) -> None:
        try:
            avoid = f'"{job["matched"]}"' if job["matched"].strip() else "the marked phrasing"
            prompt = sentence_prompt(job["sentence"], job["paragraph"], avoid, self.queue.excerpts)
            versions = parse_versions(factory(0.8)(prompt))
            own = self.patterns.get(job["phrase"], (None, None))[1]
            versions = [v for v in versions if v != job["sentence"] and not find_phrases(v, self.patterns, self.phrases)
                        and not (own and own.search(v))]
            s, e = job["span"]
            p, para = self._passage_holding(stored, job["word_index"])
            graded = []
            for v in versions:
                paragraph = job["paragraph"][:s] + v + job["paragraph"][e:]
                score = toward = raw = None
                if p is not None and hasattr(self.engine, "passage_both"):
                    texts = list(p["texts"])
                    now = self.engine.passage_both(texts)[1]
                    texts[para["pos"]] = paragraph
                    score, raw = self.engine.passage_both(texts)
                    cut = self.engine.logit_at(self.engine.threshold(stored["sensitivity"]))
                    toward = None if now <= cut else round(min(1.0, max(0.0, (now - raw) / (now - cut))), 2)
                graded.append({"text": v, "paragraph": paragraph, "toward": toward, "score": None if score is None else round(score, 3), "_raw": raw})
            if all(g["_raw"] is not None for g in graded):
                graded.sort(key=lambda g: g["_raw"])
            for g in graded:
                g.pop("_raw")
            update = {"state": "ready", "versions": graded,
                      "reason": "" if graded else "Every version still used stock phrasing; try again or edit it yourself."}
        except Exception as exc:  # shown in the panel; the service keeps running
            update = {"state": "unavailable", "versions": [], "reason": _plain_reason(exc, self.queue.rewriter)}
        with self.lock:
            job.update(update, elapsed=round(time.monotonic() - job["started"], 1))

    def phrase_poll(self, q: dict):
        job = self.jobs.get(q.get("job", ""))
        if job is None:
            return 404, {"error": "That suggestion has expired; ask again."}
        elapsed = job.get("elapsed") if job["state"] != "running" else round(time.monotonic() - job["started"], 1)
        return 200, {"state": job["state"], "versions": job["versions"], "reason": job["reason"], "sentence": job["sentence"],
                     "elapsed": elapsed, "rewriter": self.queue.rewriter}

    def phrase_replace(self, body: dict):
        """Swap a version of the sentence in; logged in the review log as a sentence written by the rewriter."""
        job = self.jobs.get(body.get("job", ""))
        stored = self.engine.scans.get(body.get("scan_id", ""))
        if stored is None:
            return EXPIRED
        if job is None or job["state"] != "ready":
            return 404, {"error": "That suggestion has expired; ask again."}
        i = body.get("index")
        if not isinstance(i, int) or not 0 <= i < len(job["versions"]):
            raise ValueError("That version is no longer available; ask again.")
        if not stored["doc_path"]:
            raise ValueError("Save the document first, so the review log knows which file the change belongs to.")
        words = stored["word_paragraphs"]
        if para_hash(str(body.get("current_text", ""))) != job["hash"] or para_hash(words[job["word_index"]]) != job["hash"]:
            return 409, {"error": STALE}
        version = job["versions"][i]
        paragraph = version["paragraph"]
        refusal = self._cannot_write(stored, [(words[job["word_index"]], paragraph)])
        if refusal:
            return refusal
        p, para = self._passage_holding(stored, job["word_index"])
        out = {"paragraph": paragraph, "new_hash": para_hash(paragraph), "passage_id": None, "score": None, "group": None, "progress": None}
        with self.lock:
            path = ledger_path(stored["doc_path"], self.home)
            from ..remediate import load_ledger

            led = load_ledger(path)
            ledger_id = stored.get("ledger_ids", {}).get(p["id"], p["id"]) if p is not None else None
            record_edit(led, "sentence", job["hash"], para_hash(paragraph), self.queue.rewriter, len(version["text"].split()), ledger_id)
            save_ledger(led, path)
            if p is not None:
                texts, score, group, progress = self._rescore(stored, p, p["texts"], {para["pos"]: paragraph})
                p["texts"], p["score"], p["group"], p["progress"] = texts, score, group or "cleared", progress
                para["text"], para["hash"] = paragraph, para_hash(paragraph)
                out.update(passage_id=p["id"], score=score, group=group, progress=progress,
                           clears=score <= self.engine.threshold(stored["sensitivity"]))
            words[job["word_index"]] = paragraph  # a second Use finds the paragraph changed, and is refused
        return 200, out

    def decide(self, body: dict):
        """Keep (the author's own writing) or disclose (AI-assisted) a passage, recorded in the review log."""
        stored = self.engine.scans.get(body.get("scan_id", ""))
        if stored is None:
            return EXPIRED
        p = stored["passages"].get(body.get("passage_id", ""))
        if p is None:
            return 404, {"error": "That passage is not in this scan; Rescan."}
        if body.get("decision") not in DECISIONS:
            raise ValueError("Choose Keep or Declare AI-assisted.")
        if not stored["doc_path"]:
            raise ValueError("Save the document first, so the review log knows which file the answer belongs to.")
        with self.lock:
            path = ledger_path(stored["doc_path"], self.home)
            from ..remediate import load_ledger

            led = load_ledger(path)
            ledger_id = stored.get("ledger_ids", {}).get(p["id"], p["id"])
            status = record_decision(led, ledger_id, body["decision"])
            save_ledger(led, path)
            p["decision"] = status
        return 200, {"status": status, "ledger_id": ledger_id}

    def models(self, q: dict):
        """The local models installed in Ollama, for the rewriter list, each with plain descriptors."""
        current = self.settings["claude_model"] if self.settings["claude_opt_in"] else self.settings["local_rewriter"]
        try:
            found = self.model_lister()
        except Exception as exc:  # Ollama not running: the panel keeps the current name and says why
            return 200, {"models": self._claude_models(), "current": current,
                         "error": f"Ollama is not reachable, so no local models are listed: {exc}"}
        models = []
        for m in found:
            words = model_descriptors(m["name"], m.get("size") or 0, m.get("parameter_size") or "")
            size = f"{m['size'] / 1e9:.1f} GB" if m.get("size") else ""
            models.append({"name": m["name"], "kind": "local", "descriptors": words,
                           "label": " · ".join([m["name"], *([size] if size else []), *words])})
        return 200, {"models": models + self._claude_models(), "current": current, "error": ""}

    @staticmethod
    def _claude_models() -> list[dict]:
        return [{"name": n, "kind": "claude", "descriptors": d, "label": " · ".join([n, *d, "sends text to Anthropic"])}
                for n, d in CLAUDE_MODELS]

    @property
    def api_key(self) -> Optional[str]:
        """The key entered in the panel (kept encrypted), else ANTHROPIC_API_KEY."""
        return self._api_key or os.environ.get("ANTHROPIC_API_KEY")

    @api_key.setter
    def api_key(self, key: Optional[str]) -> None:
        self._api_key = key

    def _claude_factory(self, model: str):
        return claude_factory(model, self.api_key, self._key_rejected, self._record_usage)

    def _record_usage(self, model: str, usage: dict) -> None:
        record_usage(self.home, model, usage, "rewrite")

    def claude_usage(self) -> dict:
        return usage_totals(self.home)

    def _key_rejected(self, exc) -> None:
        self.key_rejected = True  # the panel asks for the key again

    def get_settings(self, q: dict):
        return 200, {**self.settings, "rewriter": self.queue.rewriter, "claude_notice": CLAUDE_NOTICE,
                     "has_api_key": bool(self.api_key), "key_hint": (self.api_key or "")[-4:], "key_rejected": self.key_rejected,
                     "key_kept": can_store(), "claude_usage": self.claude_usage(), "excerpts_ready": self.samples is not None}

    def set_settings(self, body: dict):
        with self.lock:
            key = str(body.get("api_key") or "").strip()
            if key:
                if any(c.isspace() for c in key) or len(key) < 20:
                    raise ValueError("That does not look like an Anthropic API key.")
                self.api_key, self.key_rejected = key, False
                save_key(self.home, key)
                if self.settings["claude_opt_in"]:  # the rewriter in use takes the new key at once
                    self.queue.set_rewriter(self._claude_factory(self.settings["claude_model"]), self.settings["claude_model"], on_request_only=True)
            choice = str(body.get("rewriter") or "")
            if choice in dict(CLAUDE_MODELS):
                body = {**body, "claude_opt_in": True, "claude_model": choice}
            elif choice:
                body = {**body, "claude_opt_in": False, "local_rewriter": choice}
            if "claude_opt_in" in body:
                if body["claude_opt_in"]:
                    if not body.get("acknowledged_notice"):
                        raise ValueError("Please confirm the notice first: " + CLAUDE_NOTICE)
                    if not self.api_key or self.key_rejected:
                        raise ValueError("Enter your Anthropic API key first.")
                    model = str(body.get("claude_model") or self.settings["claude_model"])
                    self.settings.update(claude_opt_in=True, claude_model=model, send_excerpts_to_claude=bool(body.get("send_excerpts_to_claude")))
                    self.queue.set_rewriter(self._claude_factory(model), model, on_request_only=True)
                    if not self.settings["send_excerpts_to_claude"]:
                        self.queue.excerpts = []
                else:
                    self.settings["claude_opt_in"] = False
                    self.queue.set_rewriter(ollama_factory(self.settings["local_rewriter"]), self.settings["local_rewriter"])
            if body.get("local_rewriter"):
                self.settings["local_rewriter"] = str(body["local_rewriter"])
                if not self.settings["claude_opt_in"]:
                    self.queue.set_rewriter(ollama_factory(self.settings["local_rewriter"]), self.settings["local_rewriter"])
            if "include_undated" in body and bool(body["include_undated"]) != self.settings["include_undated"]:
                self.settings["include_undated"] = bool(body["include_undated"])
                self._load_samples_in_background()
            self._save_settings()
        return self.get_settings({})

    # ------------------------------------------------------------ helpers

    def _save_settings(self) -> None:
        keep = {k: self.settings[k] for k in ("local_rewriter", "include_undated")}  # Claude is never switched on at start
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "settings.json").write_text(json.dumps(keep), encoding="utf-8")

    def _load_samples_in_background(self) -> None:
        if not self.sources_file:
            return

        def work():
            try:
                self.samples = own_samples(self.sources_file, include_undated=self.settings["include_undated"])
            except Exception:
                self.samples = []
            try:  # counts only: which stock phrases are clearly rarer in your writing than in the AI samples
                ai = [p.read_text(encoding="utf-8", errors="replace") for p in (self.sources_file.parent / "ai").glob("*.txt")]
                self.phrases = phrase_table([s.text for s in self.samples], ai, self.patterns) if self.samples and ai else {}
                every = [a for alts in self.alts.values() for a in alts]
                self.alt_grades = grade_alternatives(every, [s.text for s in self.samples], ai) if self.samples and ai else {}
            except Exception:
                self.phrases = {}

        self._loader = threading.Thread(target=work, daemon=True, name="style-excerpts")
        self._loader.start()


def build_default_api(home: Path = ADDIN_HOME, sources_file: Path = Path("calibration/sources.yaml")) -> Api:
    """The real thing: the calibrated detector, the local rewriter and the author's own writing for style."""
    engine = Engine.load_default()
    saved = {}
    if (home / "settings.json").exists():
        try:
            saved = json.loads((home / "settings.json").read_text(encoding="utf-8"))
        except ValueError:
            saved = {}
    local = saved.get("local_rewriter", DEFAULT_REWRITER)
    queue = RewriteQueue(engine, ollama_factory(local), [], home / "cache", local)
    api = Api(engine, queue, home=home, samples=None, sources_file=sources_file if sources_file.is_file() else None)
    api.settings.update(local_rewriter=local, include_undated=bool(saved.get("include_undated", False)))
    if api.sources_file:
        api._load_samples_in_background()
    else:
        api.samples = []
    queue.start()
    api.start()
    return api
