# Word Add-in Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Word task-pane add-in that scans the open document with the existing detector, underlines Strong / Mild / Weak passages with an "N× more common in AI text" figure, and offers detector-checked rewrites in the author's style that Replace swaps in and the ledger records.

**Architecture:** A local HTTPS service (`provenance serve`, package `src/provenance/addin/`) wraps the existing scan, flag and ledger code and keeps the scorer warm; a plain HTML/JS task pane talks to it and uses Word annotations (WordApi 1.7) for the underlines. Rewrites are prepared in a background queue from Ollama (or opt-in Claude), each rescored inside its passage before it is offered. A one-time `provenance addin install` makes and trusts a localhost certificate and sideloads the manifest.

**Tech Stack:** Python 3.12 (stdlib `http.server` + `ssl`, threading), existing provenance modules, `cryptography` (new optional extra `addin`), Office.js (WordApi 1.7), plain JS tested with `node --test` (Node 26 is installed), pytest.

**Spec:** `docs/superpowers/specs/2026-12-06-word-addin-design.md`

## Global Constraints

- Nothing leaves the PC unless the author switches on the Claude rewriter; switching it on shows: "The flagged paragraphs (and, if ticked, your style excerpts) will be sent to Anthropic."
- The service binds to `127.0.0.1` only.
- Never say a rewrite is "human" or "verified"; every rewrite carries "Lower on this detector only."
- The add-in changes nothing in the document except text the author chose to Replace; annotations are not saved into the file.
- Groups: Strong = raw score > `cal.threshold_for("strict")`; Mild = flagged at the chosen sensitivity and not Strong; Weak = scan label "uncertain". Tables are listed, never marked.
- Number shown: "N× more common in AI text than in your writing" with the score; "over N×" when floored; calibrations without the table show the score and "recalibrate to see how much more common in AI text".
- Replace is disabled for a paragraph holding a footnote/endnote reference, comment, field, hyperlink, content control or tracked revision.
- Windows Word desktop (Microsoft 365) only. No Office store publishing.
- Public repo: no manuscript text, titles or the author's writing in code, tests, fixtures or docs.
- pytest runs with `-v -rfE`, output redirected to a scratchpad log (`> <scratchpad>/pytest_<label>.txt 2>&1`), never piped through tail/grep alone.
- Commits end with the attribution lines the session gives; no model identifiers in commit text.

## Review Focus

1. **Document edited between scan and Replace.** The paragraph's current text no longer matches what was scored: Replace must refuse with "This paragraph changed since the scan; Rescan", never overwrite. Test in Task 6 (`test_replace_refuses_stale_paragraph`) and Task 7 (`replaceAllowed` stale case).
2. **The same paragraph text appears twice** (repeated sub-headings or boilerplate). Mapping must be order-preserving so the second occurrence is not marked in place of the first. Test in Task 3 (`test_mapping_keeps_document_order_for_duplicates`).
3. **Service restarted while Word stays open.** The pane holds a scan id the service no longer knows: endpoints answer 410 "Scan expired; Rescan", not a crash. Test in Task 6 (`test_unknown_scan_id_is_gone`).
4. **Ollama not running or the model missing.** Suggestions report `state: "unavailable"` with the reason and still carry the self-edit tip. Test in Task 4 (`test_rewriter_down_still_gives_self_edit`).
5. **A 200-page manuscript.** `getFileAsync` returns the file in slices and the body is tens of MB: the pane joins all slices; the service accepts up to 100 MB and rejects more with a plain message. Test in Task 6 (`test_upload_size_limit`) and Task 7 (`joinSlices`).

---

### Task 1: "N× more common in AI text" table in the calibration

**Files:**
- Modify: `src/provenance/calibrate.py` (CalibratedModel field + method; `fit_and_evaluate` fills it)
- Test: `tests/test_calibrate.py`

**Interfaces:**
- Produces: `CalibratedModel.ai_ratio: dict` (default `{}`; keys `score: list[float]`, `ratio: list[float]`, `floored: list[bool]`); `CalibratedModel.ratio_for(p: float) -> Optional[tuple[float, bool]]` (None when `ai_ratio` is empty); `ai_ratio_table(p_own: np.ndarray, p_ai: np.ndarray, floor: int = 5) -> dict`.

- [ ] **Step 1: Write the failing tests**

```python
def test_ai_ratio_table_counts_shares_and_floors_thin_tails():
    p_own = np.array([0.1] * 90 + [0.5] * 8 + [0.95] * 2)   # 100 own windows
    p_ai = np.array([0.2] * 10 + [0.6] * 40 + [0.97] * 50)  # 100 AI windows
    t = ai_ratio_table(p_own, p_ai)
    i = t["score"].index(0.95)
    assert t["floored"][i] is True                 # only 2 own windows >= 0.95, floored to 5
    assert t["ratio"][i] == pytest.approx(0.50 / 0.05)
    j = t["score"].index(0.5)
    assert t["ratio"][j] == pytest.approx(0.90 / 0.10) and t["floored"][j] is False
    assert all(a <= b for a, b in zip(t["ratio"], t["ratio"][1:]))  # monotone

def test_ratio_for_uses_the_step_at_or_below_the_score_and_old_models_have_none():
    m = _tiny_model()  # existing helper or a minimal CalibratedModel
    assert m.ratio_for(0.9) is None
    m.ai_ratio = {"score": [0.0, 0.5, 0.9], "ratio": [1.0, 4.0, 30.0], "floored": [False, False, True]}
    assert m.ratio_for(0.93) == (30.0, True)
    assert m.ratio_for(0.62) == (4.0, False)

def test_old_model_json_without_ai_ratio_still_loads(tmp_path):  # load() must tolerate the missing key
    ...
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_calibrate.py -k "ai_ratio or ratio_for or old_model_json" -v -rfE > <scratchpad>/pytest_t1.txt 2>&1`
Expected: FAIL (`ai_ratio_table` not defined).

- [ ] **Step 3: Implement**

`ai_ratio_table`: grid `score = [round(0.05*k, 2) for k in range(21)]`; for each s: `k_ai = (p_ai >= s).sum()`, `k_own = (p_own >= s).sum()`, `floored = k_own < floor`, `ratio = (k_ai/len(p_ai)) / (max(k_own, floor)/len(p_own))`; then `ratio = np.maximum.accumulate(ratio)`; round ratios to 1 decimal. In `fit_and_evaluate`, call it with the cross-fitted probabilities: own = `p_cf[np.isin(strata, OWN) & (y == 0)]`, AI = `p_cf[y == 1]`, and pass `ai_ratio=` to the `CalibratedModel(...)`. `ratio_for(p)`: largest grid index with `score <= p`. `load()` already passes JSON keys straight through, so a default of `{}` makes old files load.

- [ ] **Step 4: Run the tests, then the whole calibrate suite**

Run: `uv run pytest tests/test_calibrate.py -v -rfE > <scratchpad>/pytest_t1.txt 2>&1`
Expected: all PASS.

- [ ] **Step 5: Commit** `Calibration: store how much more common each score is in AI text`

---

### Task 2: Install, certificate, minimal service and the annotations spike

**Files:**
- Create: `src/provenance/addin/__init__.py`, `src/provenance/addin/install.py`, `src/provenance/addin/server.py`, `src/provenance/addin/static/manifest.template.xml`, `src/provenance/addin/static/spike.html`, `src/provenance/addin/static/spike.js`
- Modify: `src/provenance/cli.py` (commands `serve`, `addin-install`, `addin-uninstall`), `pyproject.toml` (extra `addin = ["cryptography>=43"]`; include `addin/static/*` as package data)
- Test: `tests/test_addin_install.py`, `tests/test_addin_server.py`

**Interfaces:**
- Produces:
  - `install.ADDIN_HOME = Path.home() / ".provenance" / "addin"` (cert, key, manifest, cache live here; outside the repo and OneDrive).
  - `install.make_certificate(home: Path) -> tuple[Path, Path]` → (`localhost.crt`, `localhost.key`), self-signed for `localhost` and `127.0.0.1`, valid 2 years; reuses existing files if still valid for 30+ days.
  - `install.write_manifest(home: Path, port: int) -> Path` → `manifest.xml` from the template with a fixed add-in GUID, `https://localhost:{port}/taskpane.html` as source, requirement set `WordApi 1.7`, and string resources for the three card titles: "Strong resemblance to AI text", "Mild resemblance to AI text", "Weak resemblance to AI text".
  - `install.register_sideload(manifest: Path) -> None` / `unregister_sideload() -> None`: value under `HKCU\Software\Microsoft\Office\16.0\WEF\Developer` (name = add-in GUID, data = manifest path).
  - `install.trust_certificate(crt: Path) -> bool`: `certutil -user -addstore Root <crt>` (Windows shows one prompt); returns False if the user declines.
  - `server.make_server(port: int = 47811, tls: bool = True, home: Path = ADDIN_HOME, app: Optional["Api"] = None) -> ThreadingHTTPServer`: serves `addin/static/` at `/` and `GET /status` → `{"ok": true, "version": __version__}`; binds `127.0.0.1`.
- `cli serve [--port 47811]`, `cli addin-install [--port]`, `cli addin-uninstall`: print each thing done, in plain words.

- [ ] **Step 1: Write failing tests**

```python
def test_certificate_is_for_localhost_and_reused(tmp_path):
    crt, key = make_certificate(tmp_path)
    first = crt.stat().st_mtime_ns
    cert = x509.load_pem_x509_certificate(crt.read_bytes())
    names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert "localhost" in names.get_values_for_type(x509.DNSName)
    assert make_certificate(tmp_path) == (crt, key) and crt.stat().st_mtime_ns == first

def test_manifest_points_at_localhost_and_needs_wordapi_17(tmp_path):
    xml = write_manifest(tmp_path, 47811).read_text(encoding="utf-8")
    assert "https://localhost:47811/taskpane.html" in xml and 'Name="WordApi" MinVersion="1.7"' in xml
    assert "Strong resemblance to AI text" in xml

def test_status_and_static_files_on_loopback_only():
    srv = make_server(port=0, tls=False)
    assert srv.server_address[0] == "127.0.0.1"
    # run in a thread; GET /status -> {"ok": True, ...}; GET /spike.html -> 200
```

- [ ] **Step 2: Run to see them fail** — `uv run pytest tests/test_addin_install.py tests/test_addin_server.py -v -rfE > <scratchpad>/pytest_t2.txt 2>&1`; expected FAIL (module missing).

- [ ] **Step 3: Implement** the interfaces above. `uv sync --extra addin` first. The registry and certutil calls are not unit-tested (they touch the real machine); keep them as thin functions.

- [ ] **Step 4: Run tests** — same command; expected PASS.

- [ ] **Step 5: Spike page.** `spike.html` (task pane) with buttons: *Underline first paragraph* (inserts one critique annotation with each available colour scheme on the first three paragraphs, `popupOptions.suggestions = ["Option one", "Option two"]`, title from the manifest resource), *List events* (logs `onAnnotationClicked` / `onAnnotationPopupAction` payloads into the pane), *Remove all*.

- [ ] **Step 6: Manual spike with the author (stop here until done).** Author runs `uv sync --extra addin`, `uv run provenance addin-install`, `uv run provenance serve`, opens a throwaway .docx in Word, Home → Add-ins → the add-in. Record in `docs/superpowers/plans/2026-12-06-word-addin-spike.md`:
  - WordApi 1.7 available? Underlines appear? Which colour schemes exist (expect red, green, blue, lavender, berry)?
  - Card: does the title come from manifest resources only (static)? How many suggestions, how many characters show?
  - Does accepting a suggestion fire `onAnnotationPopupAction` with the suggestion text?
  - Save, close, reopen: are annotations gone? Unzip the saved .docx and search `document.xml` for any annotation trace.
  - Can the task pane be undocked and dragged, and does Word remember its place?
  - **If WordApi 1.7 is missing:** use the spec's fallback (panel list + click-to-scroll, no underlines) and tell the author before Task 7.
  - Map colours: Strong = red, Mild = berry, Weak = lavender (adjust to what exists; record it).

- [ ] **Step 7: Commit** `Add-in: install command, local service and annotations spike`

---

### Task 3: Scan core — passages, groups, numbers and paragraph mapping

**Files:**
- Create: `src/provenance/addin/core.py`
- Test: `tests/test_addin_core.py` (uses the existing `book_docx` fixture and a calibration built without the language model, as other tests do)

**Interfaces:**
- Consumes: `run_scan`, `build_flags`, `build_uncertain` (remediate), `segment.normalise`, `extract_features`, `CalibratedModel.threshold_for/ratio_for/probability`.
- Produces:
  - `class Engine` — `Engine(cal: CalibratedModel, scorer, lexicon)`; `Engine.load_default() -> Engine` (calibration/model.json + the scorer it names, loaded once).
  - `Engine.scan(docx_bytes: bytes, word_paragraphs: list[str], sensitivity: str) -> dict` returning `{"scan_id": str, "sensitivity", "gates_passed": bool, "ranges": {...}, "passages": [Passage...], "tables": [...], "unmatched": [...]}` and keeping the scan in memory (latest 5 scans).
  - Passage dict: `id` (flag id, `U-nnn` for weak), `group` ("strong" | "mild" | "weak"), `score` (raw), `smoothed_only: bool`, `ratio: Optional[float]`, `ratio_floored: bool`, `reasons`, `tip` (first of `options`), `paragraphs: [{"word_index": int, "text": str, "hash": str}]`, `section`.
  - `group_for(score: dict, cal, sensitivity) -> Optional[str]` (None for "human").
  - `ranges(cal, sensitivity) -> dict` → `{"strong": "over 50×", "mild": "10–49×", "weak": "under 10×"}` from `ratio_for` at the strict cutoff, the sensitivity cutoff and half of it; `{}` without a table.
  - `map_paragraphs(block_texts: list[str], word_paragraphs: list[str]) -> list[Optional[int]]` — order-preserving forward match on `normalise()` text; None where no match.
  - `Engine.passage_score(texts: list[str]) -> float` — `cal.probability(extract_features("\n".join(normalise(t) for t in texts), scorer, lexicon))`, the same text `Window.text` builds.

- [ ] **Step 1: Write failing tests**

```python
def test_groups_follow_the_calibration_cutoffs(tiny_cal):
    s = lambda p, flagged, label: {"probability": p, "flagged": flagged, "label": label}
    assert group_for(s(0.95, True, "resembles AI text"), tiny_cal, "balanced") == "strong"
    assert group_for(s(0.70, True, "resembles AI text"), tiny_cal, "balanced") == "mild"
    assert group_for(s(0.40, False, "uncertain"), tiny_cal, "balanced") == "weak"
    assert group_for(s(0.05, False, "likely human"), tiny_cal, "balanced") is None

def test_mapping_keeps_document_order_for_duplicates():
    blocks = ["Intro text.", "Key questions", "Body two.", "Key questions"]
    word = ["Title", "Intro text.", "Key questions", "x", "Body two.", "Key questions"]
    assert map_paragraphs(blocks, word) == [1, 2, 4, 5]

def test_unmatched_paragraphs_are_reported_not_guessed():
    assert map_paragraphs(["Gone."], ["Other."]) == [None]

def test_scan_returns_passages_with_word_indexes_and_no_ratio_on_old_calibration(book_docx, engine_no_model):
    out = engine_no_model.scan(book_docx.read_bytes(), _word_paragraphs(book_docx), "sensitive")
    assert out["scan_id"] and all("word_index" in p for x in out["passages"] for p in x["paragraphs"])
    assert all(x["ratio"] is None for x in out["passages"])  # model without ai_ratio
```

- [ ] **Step 2: Run to fail** — `uv run pytest tests/test_addin_core.py -v -rfE > <scratchpad>/pytest_t3.txt 2>&1`.
- [ ] **Step 3: Implement** — `scan` writes the bytes to a temp file inside `ADDIN_HOME/tmp`, runs `check_docx` then `run_scan` with the `SegmentConfig` the CLI builds (move that construction into a shared helper `cli_segment_config(cal, grid_min_words=20, tables=True)` in `scan.py` and use it from both places), builds flags/uncertain, groups, ratios and mapping; deletes the temp file.
- [ ] **Step 4: Run tests and the existing scan tests** — add `tests/test_trail_scan.py tests/test_tables.py` to the command; expected PASS.
- [ ] **Step 5: Commit** `Add-in: scan core with groups, AI-frequency figures and paragraph mapping`

---

### Task 4: Rewrites in the author's style, checked by the detector

**Files:**
- Create: `src/provenance/addin/rewrite.py`
- Test: `tests/test_addin_rewrite.py`

**Interfaces:**
- Consumes: `Engine.passage_score`, `aigen.ollama_completer`, `aigen.anthropic_completer`, `sources.collect`.
- Produces:
  - `style_excerpts(sources_file: Path, exclude_text: str, n: int = 3, words: int = 150, include_undated: bool = False, seed: int = 0) -> list[str]` — own samples with `year` < 2022 (stratum A); stratum D only with `include_undated`; drops any excerpt whose normalised text occurs in `exclude_text`.
  - `rewrite_prompt(paragraph: str, excerpts: list[str]) -> str` — the `suggest_rewrite` instructions, then "Match the voice of these excerpts by the same author (do not copy their content):" and the excerpts.
  - `qualify(engine, passage_texts: list[str], index: int, candidate: str, original: float, cutoff: float) -> Optional[dict]` → `{"text", "score", "clears": bool}` or None when it does not lower the score.
  - `class RewriteQueue` — `RewriteQueue(engine, completer_factory, excerpts, cache_dir)`; `enqueue(scan_id, passages)` (Strong first, then Mild, document order); `prioritise(paragraph_hash)`; `get(paragraph_hash) -> dict` → `{"state": "ready"|"pending"|"unavailable", "rewrites": [...], "reason": str}`; one worker thread; two candidates per paragraph at temperatures 0.7 and 1.0; results cached on disk by paragraph hash + model name.
  - Weak paragraphs are generated only through `prioritise` (on request).

- [ ] **Step 1: Write failing tests**

```python
def test_only_rewrites_that_lower_the_passage_score_qualify(fake_engine):  # fake scores by word count
    texts = ["aaa bbb ccc", "ddd eee"]
    assert qualify(fake_engine, texts, 0, "short", original=0.8, cutoff=0.64)["clears"] is True
    assert qualify(fake_engine, texts, 0, "much much longer text here now", original=0.8, cutoff=0.64) is None

def test_excerpts_skip_post_2021_and_the_open_document(tmp_path, own_sources):
    ex = style_excerpts(own_sources, exclude_text="SAMPLE FROM 2019 that is also in the manuscript")
    assert ex and all("2023" not in e for e in ex) and all("also in the manuscript" not in e for e in ex)

def test_prompt_carries_excerpts_and_the_paragraph():
    p = rewrite_prompt("The paragraph.", ["Excerpt one."])
    assert "Excerpt one." in p and "The paragraph." in p and "do not copy" in p

def test_rewriter_down_still_gives_self_edit(fake_engine, tmp_path):
    q = RewriteQueue(fake_engine, lambda t: _raise(ConnectionError("refused")), [], tmp_path)
    q.enqueue("s1", [_passage("strong", "h1")]); q.join()
    r = q.get("h1")
    assert r["state"] == "unavailable" and "Ollama" in r["reason"]

def test_strong_before_mild_and_prioritise_jumps_the_queue(...): ...
def test_cache_survives_a_new_queue(...): ...
```

- [ ] **Step 2: Run to fail** — `uv run pytest tests/test_addin_rewrite.py -v -rfE > <scratchpad>/pytest_t4.txt 2>&1`.
- [ ] **Step 3: Implement.** Error reasons in plain words: "Ollama is not running (start it, then Rescan)" / "Model gemma4:latest is not installed (ollama pull gemma4)".
- [ ] **Step 4: Run tests** — expected PASS.
- [ ] **Step 5: Commit** `Add-in: rewrites in the author's style, offered only when they lower the score`

---

### Task 5: Ledger and disclosure record each Replace

**Files:**
- Modify: `src/provenance/remediate.py` (`STATE_TEXT["replaced"] = "Replaced with a suggested rewrite"`; `disclosure_markdown` counts and lists replaced passages and names the rewriters)
- Create: `src/provenance/addin/ledger.py`
- Test: `tests/test_addin_ledger.py`, plus a case in `tests/test_remediate.py`

**Interfaces:**
- Produces:
  - `ledger_path(doc_path: str) -> Path` — `ADDIN_HOME/ledgers/<sha1 of the normalised full path>.ledger.json`.
  - `open_ledger(doc_path, report, flags, uncertain, sensitivity) -> dict` — loads the existing ledger for that document and adds new flags by `hash`, or creates one with `new_ledger`.
  - `record_replace(ledger, flag_id: str, before_hash: str, after_hash: str, rewriter: str, score_before: float, score_after: float) -> None` — appends a history event `{"event": "replaced", "rewriter", "before_hash", "after_hash", "score_before", "score_after", "when"}` and sets status `"replaced"`.
- Disclosure wording: "N passage(s) contain text swapped in from a suggested rewrite (rewriters: gemma4:latest[, claude-…]); the author chose each one." `replaced` is not an unresolved state.

- [ ] **Step 1: Failing tests**

```python
def test_record_replace_sets_status_and_history(sample_ledger):
    record_replace(sample_ledger, "P-001", "a1", "b2", "gemma4:latest", 0.91, 0.55)
    f = sample_ledger["flags"][0]
    assert f["status"] == "replaced" and f["history"][-1]["rewriter"] == "gemma4:latest"

def test_disclosure_names_replaced_passages_and_rewriters(sample_ledger):
    record_replace(sample_ledger, "P-001", "a1", "b2", "gemma4:latest", 0.91, 0.55)
    md = disclosure_markdown(sample_ledger, "x.docx", "0" * 64)
    assert "suggested rewrite" in md and "gemma4:latest" in md
    assert "P-001" not in [f["id"] for f in unresolved(sample_ledger)]

def test_ledger_reopens_for_the_same_document_and_keeps_history(tmp_path, ...): ...
```

- [ ] **Step 2–4:** run (`pytest_t5.txt`), implement, run with `tests/test_remediate.py` too; expected PASS.
- [ ] **Step 5: Commit** `Ledger and disclosure: record passages replaced with a suggested rewrite`

---

### Task 6: Service API

**Files:**
- Modify: `src/provenance/addin/server.py`
- Create: `src/provenance/addin/api.py`
- Test: `tests/test_addin_api.py` (server on `tls=False`, port 0, fake engine and fake completer)

**Interfaces:**
- Consumes: Tasks 3–5.
- Produces `class Api` routes (JSON in/out; errors as `{"error": "<plain sentence>"}`):
  - `POST /scan` — multipart or JSON `{docx_b64, paragraphs: [str], sensitivity, doc_path}` → Engine.scan result; opens the ledger; enqueues rewrites. Body limit 100 MB → 413 "This document is too large for the add-in (over 100 MB)".
  - `GET /suggestions?scan_id&hash` → RewriteQueue.get + `tip`; 410 "Scan expired; Rescan" for an unknown scan id.
  - `POST /prioritise {scan_id, hash}` → 204.
  - `POST /replace {scan_id, passage_id, hash, current_text, rewrite_index}` → checks `hash` equals the hash of `current_text` (else 409 "This paragraph changed since the scan; Rescan"), rescores the passage with the rewrite, records the ledger, returns `{"text", "score", "clears", "group"}`.
  - `GET /settings` / `POST /settings {rewriter, claude_opt_in, include_undated}` — turning `claude_opt_in` on requires `{"acknowledged_notice": true}`; without `ANTHROPIC_API_KEY` → 400 "Set ANTHROPIC_API_KEY first".
- `cli serve` builds `Api(Engine.load_default(), ...)` and prints "Ready on https://localhost:47811 — open the add-in in Word".

- [ ] **Step 1: Failing tests** — `test_scan_then_suggestions_round_trip`, `test_unknown_scan_id_is_gone` (410), `test_replace_refuses_stale_paragraph` (409, ledger unchanged), `test_replace_records_ledger_and_returns_new_group`, `test_upload_size_limit` (413 just over 100 MB, using a streamed body), `test_claude_opt_in_needs_the_notice_and_a_key`.
- [ ] **Step 2–4:** run (`pytest_t6.txt`), implement, run all `tests/test_addin_*.py`; expected PASS.
- [ ] **Step 5: Commit** `Add-in: local service API for scan, suggestions and replace`

---

### Task 7: The task pane

**Files:**
- Create: `src/provenance/addin/static/taskpane.html`, `taskpane.css`, `taskpane.js` (Office.js glue), `logic.js` (pure functions, ES module), `tests/js/logic.test.mjs`
- Modify: `src/provenance/addin/static/manifest.template.xml` (source → `taskpane.html`); delete the spike files.

**Interfaces:**
- `logic.js` exports (all pure, tested with `node --test tests/js/`):
  - `joinSlices(slices: Uint8Array[]) -> Uint8Array`
  - `groupCounts(passages) -> {strong, mild, weak, tables}`
  - `numberLine(passage) -> string` — "12× more common in AI text than in your writing · 0.87", "over 50× … · 0.95", or "0.87 · recalibrate to see how much more common in AI text".
  - `replaceAllowed(paraInfo: {footnotes, endnotes, comments, fields, hyperlinks, contentControls, revisions: number, currentHash, scannedHash}) -> {ok: boolean, why: string}`; stale hash → `{ok: false, why: "This paragraph changed since the scan; Rescan"}`.
  - `colourFor(group) -> "red" | "berry" | "lavender"` (as recorded in the spike).
- `taskpane.js`: Scan/Rescan (getFileAsync slices → `/scan` with `body.paragraphs` texts), insert critique annotations per mapped paragraph (whole paragraph range; title resource by group; suggestions = ready rewrites), `onAnnotationClicked` and `DocumentSelectionChanged` → update the detail area only (no focus change), `onAnnotationPopupAction` and the panel's Replace → check `replaceAllowed` → `paragraph.insertText(text, "Replace")` → `/replace` → update or remove that passage's annotations; Clear marks; Settings with the Claude notice; polling `/suggestions` every 5 s for the visible paragraph only.
- Detail area shows: group + number line, top reason, rewrites (each with its new score, "clears the flag" or "lowers the passage from X to Y", and "Lower on this detector only."), the self-edit tip, Replace / Dismiss; for Weak, a "Suggest rewrites" button (calls `/prioritise`).

- [ ] **Step 1: Failing JS tests** for every `logic.js` export, including `replaceAllowed` with one footnote (blocked, "edit this one by hand"), stale hash (blocked), clean paragraph (ok), and `joinSlices` on three slices.
- [ ] **Step 2: Run** — `node --test tests/js/ > <scratchpad>/node_t7.txt 2>&1`; expected FAIL.
- [ ] **Step 3: Implement** `logic.js`, then `taskpane.html/css/js` in the plain look of the screenshot (white panel, group rows with counts and ranges, list, detail card).
- [ ] **Step 4: Run** node tests — PASS.
- [ ] **Step 5: Manual checklist with the author** on a copy of a real manuscript (record results in the spike notes file):
  1. Scan → counts and ranges show; underlines in the right colours; gates warning shown.
  2. Click an underline → card with group title and suggestions; panel detail updates; typing elsewhere is not interrupted.
  3. Replace from the card and from the panel → text swapped, formatting kept, underline updated, ledger event written.
  4. A paragraph with a footnote → Replace disabled with the message.
  5. Edit a paragraph by hand, then Replace on it → refused with "changed since the scan".
  6. Save, close, reopen → no underlines in the file; Rescan brings them back.
  7. Undock the pane, drag it, close and reopen Word → it reopens where left.
  8. Stop Ollama → "Ollama is not running" and the self-edit tip still shown.
  9. Track Changes on → Replace shows as a tracked change.
- [ ] **Step 6: Commit** `Add-in: task pane with underlines, groups and swap-in suggestions`

---

### Task 8: Documentation

**Files:**
- Modify: `README.md` (section "Word add-in": install, serve, use, what leaves the PC, limits: per-passage scores, this-detector-only, Windows desktop only), `docs/HANDOVER.md` (state of the add-in, where its files and ledgers live).

- [ ] **Step 1:** Write the sections; no manuscript names or text.
- [ ] **Step 2:** Run the full suite — `uv run pytest -v -rfE > <scratchpad>/pytest_all.txt 2>&1` and `node --test tests/js/ > <scratchpad>/node_all.txt 2>&1`; expected all PASS.
- [ ] **Step 3: Commit** `README and handover: the Word add-in`
