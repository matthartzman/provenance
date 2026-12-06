"""The JSON API behind the task pane: scan, suggestions, prioritise, replace and settings.

``Api.handle(method, path, query, body)`` returns ``(status, payload)``; errors are ``{"error": "<plain sentence>"}``.
Nothing here sends text off the PC unless the author has switched on the Claude rewriter in Settings.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import threading
from pathlib import Path
from typing import Optional

from ..remediate import save_ledger
from .core import Engine, para_hash
from .install import ADDIN_HOME
from .alternatives import grade_alternatives, load_alternatives, options_for
from .ledger import DECISIONS, ledger_path, open_ledger, record_decision, record_replace
from .phrases import find_phrases, phrase_patterns, phrase_table
from .rewrite import RewriteQueue, own_samples, pick_excerpts

DEFAULT_REWRITER = "gemma4:latest"
DEFAULT_CLAUDE = "claude-sonnet-5-5"
CLAUDE_NOTICE = "The flagged paragraphs (and, if ticked, your style excerpts) will be sent to Anthropic."
EXPIRED = (410, {"error": "Scan expired; Rescan."})
STALE = "This paragraph changed since the scan; Rescan."


def ollama_factory(model: str):
    from ..aigen import ollama_completer

    return lambda t: ollama_completer(model, temperature=t, timeout=600, min_words=1)


def claude_factory(model: str):
    from ..aigen import anthropic_completer

    return lambda t: anthropic_completer(model)


class Api:
    def __init__(self, engine: Engine, queue: RewriteQueue, home: Path = ADDIN_HOME, samples: Optional[list] = None, sources_file: Optional[Path] = None):
        self.engine, self.queue, self.home = engine, queue, Path(home)
        self.samples = samples  # the author's own writing for style excerpts; None while still loading
        self.sources_file = sources_file
        self.lock = threading.RLock()
        self._loader: Optional[threading.Thread] = None
        self.patterns = phrase_patterns()
        self.phrases: dict = {}  # phrase -> counts in your writing and the AI samples; built with the style examples
        self.alts = load_alternatives()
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
            ("GET", "/suggestions"): self.suggestions,
            ("GET", "/progress"): self.progress,
            ("GET", "/scan-progress"): lambda q: (200, self.engine.scan_progress()),
            ("POST", "/prioritise"): self.prioritise,
            ("POST", "/replace"): self.replace,
            ("POST", "/decide"): self.decide,
            ("GET", "/settings"): self.get_settings,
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
        try:
            data = base64.b64decode(body.get("docx_b64") or "", validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("The document did not arrive intact; try Scan again.")
        if not data:
            raise ValueError("No document was sent; try Scan again.")
        paragraphs = [str(p) for p in body.get("paragraphs") or []]
        sensitivity = body.get("sensitivity", "balanced")
        doc_path = str(body.get("doc_path") or "")
        out = self.engine.scan(data, paragraphs, sensitivity, doc_path)
        stored = self.engine.scans[out["scan_id"]]
        if self._loader is not None and self._loader.is_alive():  # the first scan after start waits for the style examples (~40 s)
            self.engine.set_scan_phase("finishing")
            self._loader.join(timeout=120)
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
        out["phrases"] = [
            {**hit, "word_index": i, "hash": para_hash(text),
             "alternatives": options_for(text[hit["start"]: hit["start"] + hit["length"]], hit["phrase"], self.alts, self.alt_grades)}
            for i, text in enumerate(paragraphs)
            for hit in find_phrases(text, self.patterns, self.phrases)
        ]
        out["phrases_ready"] = bool(self.phrases)
        out["suggestions"] = self.queue.counts()
        out["rewriter"] = self.queue.rewriter
        out["excerpts_ready"] = self.samples is not None
        return 200, out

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
        r = self.queue.get(para["hash"])
        return 200, {**r, "passage_id": p["id"], "group": p["group"], "score": p["score"], "ratio": p["ratio"],
                     "ratio_floored": p["ratio_floored"], "reasons": p["reasons"], "tip": p["tip"],
                     "cutoff": self.engine.threshold(stored["sensitivity"]), "rewriter": self.queue.rewriter}

    def progress(self, q: dict):
        return 200, {**self.queue.counts(), **self.queue.timing(), "rewriter": self.queue.rewriter}

    def prioritise(self, body: dict):
        stored = self.engine.scans.get(body.get("scan_id", ""))
        if stored is None:
            return EXPIRED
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
        cutoff = self.engine.threshold(stored["sensitivity"])
        progress = None
        if hasattr(self.engine, "passage_both"):  # near the top the shown score is flat: measure on the raw score
            start = p.setdefault("start_raw", self.engine.passage_both(p["texts"])[1])  # where the passage began
        texts = list(p["texts"])
        texts[para["pos"]] = text
        if hasattr(self.engine, "passage_both"):
            score, raw = self.engine.passage_both(texts)
            cut = self.engine.logit_at(cutoff)
            if start > cut:
                progress = round(min(1.0, max(0.0, (start - raw) / (start - cut))), 2)
        else:
            score = self.engine.passage_score(texts)
        score = round(score, 3)
        group = "strong" if score > self.engine.threshold("strict") else "mild" if score > cutoff else "weak" if score >= 0.5 * cutoff else None
        before = para["hash"]
        with self.lock:
            path = ledger_path(stored["doc_path"], self.home)
            from ..remediate import load_ledger

            led = load_ledger(path)
            ledger_id = stored.get("ledger_ids", {}).get(p["id"], p["id"])
            record_replace(led, ledger_id, before, para_hash(text), self.queue.rewriter, p["score"], score, words=len(text.split()))
            save_ledger(led, path)
            p["texts"], p["score"], p["group"], p["progress"] = texts, score, group or "cleared", progress
            para["text"], para["hash"], para["replaced"] = text, para_hash(text), True
        return 200, {"text": text, "score": score, "clears": score <= cutoff, "group": group, "new_hash": para["hash"],
                     "ledger_id": ledger_id, "progress": progress}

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

    def get_settings(self, q: dict):
        return 200, {**self.settings, "rewriter": self.queue.rewriter, "claude_notice": CLAUDE_NOTICE,
                     "has_api_key": bool(os.environ.get("ANTHROPIC_API_KEY")), "excerpts_ready": self.samples is not None}

    def set_settings(self, body: dict):
        with self.lock:
            if "claude_opt_in" in body:
                if body["claude_opt_in"]:
                    if not body.get("acknowledged_notice"):
                        raise ValueError("Please confirm the notice first: " + CLAUDE_NOTICE)
                    if not os.environ.get("ANTHROPIC_API_KEY"):
                        raise ValueError("Set ANTHROPIC_API_KEY first (and run `uv sync --extra api`), then restart the service.")
                    model = str(body.get("claude_model") or self.settings["claude_model"])
                    self.settings.update(claude_opt_in=True, claude_model=model, send_excerpts_to_claude=bool(body.get("send_excerpts_to_claude")))
                    self.queue.set_rewriter(claude_factory(model), model)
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
    return api
