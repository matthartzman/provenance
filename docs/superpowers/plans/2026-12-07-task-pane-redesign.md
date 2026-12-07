# Task Pane Redesign Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rebuild the Word add-in's task pane as swapping views (List, Passage, Phrase hint, Em-dash preview, Settings) that work on one target at a time and always say which part of the document they reflect, with one meter, rewrite status on every list item and a two-card rewriter choice.

**Architecture:** Plain HTML/CSS/ES modules as today, no build step. Every decision about wording, ordering, meter maths, badges, navigation and diffs is a pure function in `static/logic.mjs` with `node --test` coverage; `taskpane.js` keeps Office.js calls, the view switcher and DOM wiring. The service gains one batch request (`GET /suggestion-states`), thresholds in `/scan`, and re-grading of rewrites after another paragraph of the same passage was replaced.

**Tech Stack:** Office.js (WordApi 1.7), vanilla JS modules, Node's built-in test runner, Python 3 stdlib HTTP service, pytest.

**Spec:** `docs/superpowers/specs/2026-12-07-task-pane-redesign-design.md`

## Global Constraints

- Never loosen a detection gate; no change to scoring, calibration, groups or thresholds.
- Claude rewrites only paragraphs the author asks for (`RewriteQueue.on_request_only`, `sends_text`, `rewrites_on_request`); `Api.set_settings` keeps refusing Claude without `acknowledged_notice` and a key.
- Display logic in `src/provenance/addin/static/logic.mjs`, tested in `tests/js/logic.test.mjs`.
- No build step, no new dependencies.
- Repo is public: no manuscript text in tests, fixtures or commits. Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`, no model identifiers in the subject. Never push or merge.
- Pytest: `uv run pytest tests/ -v -rfE > "<scratchpad>/pytest_<label>.txt" 2>&1`, then read its tail.
- Copy: "clear" means under the flag line (the chosen sensitivity's threshold). The word "cut-off" never reaches the author. No commands, file names or "(untested)" in pane text.
- Pane width 320 px; every control reachable by keyboard; each view's `<h2 tabindex="-1">` takes focus when the view opens.

## Review Focus

1. **A scan with zero passages and zero phrase hints** → List view shows "Nothing flagged" and the tabs with zeros; Next/Back never throw. (Task 3 `visiblePassages` empty test; Task 7 checks it in the harness.)
2. **The author edits the shown paragraph in Word, then clicks Replace** → Replace is disabled with the "changed since the scan" warning; never writes. (Task 8 harness step; `replaceAllowed` already tested.)
3. **Calibration without ratios or raw scores** (`ratio: null`, no `progress`) → no "×" line, meter still placed by probability, no "Your changes" line. (Task 4 tests.)
4. **A passage whose paragraphs are all non-key or all dismissed** → badge "Dismissed" or the right ask state, Next marked paragraph returns `null` and the pane moves to the next passage. (Task 3 and Task 5 tests.)
5. **Service restarted mid-session (410 from any request)** → the view that made the request says "The service restarted, so this scan expired; press Rescan." in its own message area. (Task 8 step.)

---

### Task 1: Service — batch rewrite states and thresholds

**Files:**
- Modify: `src/provenance/addin/api.py` (`handle` routes, `scan`, new `suggestion_states`)
- Modify: `src/provenance/addin/rewrite.py` (`RewriteQueue.states`, `_plain_reason`)
- Test: `tests/test_addin_api.py`, `tests/test_addin_rewrite.py`

**Interfaces:**
- Produces: `GET /suggestion-states?scan_id=…` → `{"states": {hash: {"state": str, "ahead": int, "count": int, "refused": bool}}, "sends_text": bool}`; `/scan` response gains `"thresholds": {"strong": float, "flag": float, "weak": float}`.
- Produces: `RewriteQueue.states(hashes: list[str]) -> dict[str, dict]` (same per-hash shape; unknown hash → `{"state": "unknown", "ahead": 0, "count": 0, "refused": False}`).

- [ ] **Step 1: Write the failing tests** in `tests/test_addin_api.py`:

```python
def test_suggestion_states_answers_for_every_paragraph_in_one_request(service, book_docx):
    base, api, eng, queue, _ = service
    status, out = _scan(base, book_docx)
    hashes = {para["hash"] for p in out["passages"] for para in p["paragraphs"]}
    status, res = call(f"{base}/suggestion-states?scan_id={out['scan_id']}")
    assert status == 200 and set(res["states"]) == hashes and res["sends_text"] is False
    one = next(iter(res["states"].values()))
    assert set(one) == {"state", "ahead", "count", "refused"} and "rewrites" not in one

def test_suggestion_states_counts_ready_rewrites(service, book_docx):
    base, out, p, para, home = _with_a_qualifying_rewrite(service, book_docx)
    status, res = call(f"{base}/suggestion-states?scan_id={out['scan_id']}")
    assert res["states"][para["hash"]]["state"] == "ready" and res["states"][para["hash"]]["count"] == 1

def test_suggestion_states_for_an_expired_scan_is_gone(service):
    status, out = call(f"{service[0]}/suggestion-states?scan_id=nope")
    assert status == 410

def test_scan_returns_the_thresholds_the_groups_are_cut_at(service, book_docx):
    base, api, eng, queue, _ = service
    status, out = _scan(base, book_docx)
    assert out["thresholds"] == {"strong": eng.threshold("strict"), "flag": eng.threshold("balanced"),
                                 "weak": 0.5 * eng.threshold("balanced")}
```

and in `tests/test_addin_rewrite.py`:

```python
def test_plain_reasons_carry_no_commands():
    for msg in ["cannot reach Ollama at …", "model not found (404)"]:
        text = _plain_reason(RuntimeError(msg), "gemma4:latest")
        assert "ollama pull" not in text and "run:" not in text
    assert _plain_reason(RuntimeError("model not found (404)"), "gemma4:latest") == \
        "The model gemma4:latest isn't installed on this PC: choose another in Settings."
    assert _plain_reason(RuntimeError("cannot reach Ollama"), "x") == \
        "The program that writes rewrites on this PC isn't running: start it, then press Try again."
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_addin_api.py tests/test_addin_rewrite.py -v -rfE > "<scratchpad>/pytest_t1.txt" 2>&1`, read the tail.
Expected: the five new tests FAIL (404 route, KeyError `thresholds`, old reason text). Update any existing test that asserted the old `_plain_reason` text to the new text.

- [ ] **Step 3: Implement**

`RewriteQueue.states(hashes)` reads every job under one lock (`ahead` computed as in `get`; `count = len(job["rewrites"])`; `refused = bool(job.get("refused"))`). `Api.suggestion_states(q)` returns `EXPIRED` for an unknown scan, else the states for every paragraph hash in `stored["passages"]` plus `sends_text = self.queue.on_request_only`. Route `("GET", "/suggestion-states")`. `scan` adds `out["thresholds"]` from `self.engine.threshold("strict")`, `self.engine.threshold(sensitivity)` and half of the latter. `_plain_reason` returns the two sentences in the test.

- [ ] **Step 4: Run the tests to see them pass** (same command). Expected: all PASS.

- [ ] **Step 5: Commit** — `Add-in service: one request answers every paragraph's rewrite state; the scan returns the thresholds its groups are cut at; rewriter errors carry no commands`

---

### Task 2: Service — re-grade rewrites after another paragraph was replaced

**Files:**
- Modify: `src/provenance/addin/rewrite.py` (`RewriteQueue.regrade`)
- Modify: `src/provenance/addin/api.py` (`suggestions`)
- Test: `tests/test_addin_api.py`

**Interfaces:**
- Produces: `RewriteQueue.regrade(h: str, texts: list[str], pos: int, original: float, cutoff: float) -> None` — re-runs `qualify` on each ready rewrite of job `h` against `texts` (with raw scores when the engine has `passage_both`), drops rewrites that no longer lower the score, re-sorts by score, stores `texts`/`original` on the job, and sets `reason` to `"Your other changes already did what these rewrites did; none lowers the passage further."` when all drop out.
- `GET /suggestions` answer unchanged in shape.

- [ ] **Step 1: Write the failing test**

```python
def test_rewrites_are_regraded_after_another_paragraph_of_the_passage_was_replaced(service, book_docx):
    base, api, eng, queue, home = service
    eng.passage_both = lambda texts: (0.99, 5.0 - 2 * sum(t == "Short rewrite." for t in texts))
    eng.logit_at = lambda p: 1.0
    status, out = _scan(base, book_docx)
    p = next(x for x in out["passages"] if len(x["paragraphs"]) >= 2)
    queue.run_pending()
    first, second = p["paragraphs"][0], p["paragraphs"][1]
    _, s = call(f"{base}/suggestions?scan_id={out['scan_id']}&hash={second['hash']}")
    assert s["rewrites"][0]["toward"] == 0.5            # raw 5 -> 3, line at 1
    call(base + "/replace", {"scan_id": out["scan_id"], "passage_id": p["id"], "hash": first["hash"],
                             "current_text": first["text"], "rewrite_index": 0})
    _, s = call(f"{base}/suggestions?scan_id={out['scan_id']}&hash={second['hash']}")
    assert s["rewrites"][0]["toward"] == 1.0            # now measured from raw 3: 3 -> 1 reaches the line
```

- [ ] **Step 2: Run it to see it fail.** Expected: second assert sees `0.5`.

- [ ] **Step 3: Implement** — in `Api.suggestions`, when the job is `ready` with rewrites and `job["texts"] != p["texts"]`, call `self.queue.regrade(para["hash"], p["texts"], para["pos"], p["score"], cutoff)` before `self.queue.get`. `regrade` measures `toward` from the passage's current raw score (so the line is "how far this rewrite moves the passage from where it is now").

- [ ] **Step 4: Run all add-in tests** (`tests/test_addin_*.py`, log file). Expected: PASS.

- [ ] **Step 5: Commit** — `Add-in service: a paragraph's rewrites are graded again once another paragraph of its passage was replaced, so their figures agree with the passage`

---

### Task 3: logic.mjs — page order, filters, navigation, when to follow Word

**Files:**
- Modify: `src/provenance/addin/static/logic.mjs`
- Test: `tests/js/logic.test.mjs`

**Interfaces:**
- Produces (all exported):
  - `pageOrder(passages) -> passages[]` — sorted by the smallest non-null `word_index` of their paragraphs (none → end), then `window`.
  - `visiblePassages(passages, {filter, readyOnly}, states, dismissed) -> passages[]` — page order; `filter` is `"all"|"strong"|"mild"|"weak"`, matching `group` or `first_group`; `readyOnly` keeps passages where `readyToReplace` (Task 5) is true.
  - `stepIn(list, id, dir) -> item|null` — the item after (`dir=1`) or before (`-1`) the one whose `id` is `id`; no wrap.
  - `positionText(list, id) -> string` — `"3 of 14"`, or `""` when `id` is not in `list`.
  - `nextMarkedParagraph(passage, hash, dismissed) -> hash|null` — next paragraph after `hash` in the passage with `key !== false`, not `replaced`, not in `dismissed`.
  - `stepHint(phrases, k, dir, gone) -> index|null` — next/previous phrase index not in `gone` (a Set of dismissed or done indexes).
  - `shouldFollow({view, busy, cause}) -> boolean` — `busy` → false; `cause==="click"` → true; `cause==="cursor"` → `view` is `"list"|"passage"|"phrase"`.

- [ ] **Step 1: Write the failing tests**

```js
const P = (id, group, idxs, extra = {}) => ({ id, group, first_group: group, window: idxs[0] ?? 99,
  paragraphs: idxs.map((i, n) => ({ hash: `${id}-${n}`, word_index: i, key: true })), ...extra });

test("passages are listed in page order whatever their group", () => {
  const ps = [P("a", "strong", [40]), P("b", "weak", [3]), P("c", "mild", [12]), P("d", "mild", [])];
  assert.deepEqual(pageOrder(ps).map((p) => p.id), ["b", "c", "a", "d"]);
});

test("tabs filter by group or by the group a passage started in; ready-only narrows further", () => {
  const ps = [P("a", "strong", [1]), P("b", "mild", [2]), P("c", "weak", [3], { first_group: "mild" })];
  assert.deepEqual(visiblePassages(ps, { filter: "mild", readyOnly: false }, {}, new Set()).map((p) => p.id), ["b", "c"]);
  const states = { "a-0": { state: "ready", count: 2 } };
  assert.deepEqual(visiblePassages(ps, { filter: "all", readyOnly: true }, states, new Set()).map((p) => p.id), ["a"]);
  assert.deepEqual(visiblePassages([], { filter: "all", readyOnly: false }, {}, new Set()), []);
});

test("next and previous stop at the ends; position reads n of m", () => {
  const list = [{ id: "a" }, { id: "b" }, { id: "c" }];
  assert.equal(stepIn(list, "b", 1).id, "c");
  assert.equal(stepIn(list, "c", 1), null);
  assert.equal(stepIn(list, "a", -1), null);
  assert.equal(positionText(list, "b"), "2 of 3");
  assert.equal(positionText(list, "zz"), "");
});

test("next marked paragraph skips unmarked, replaced and dismissed ones", () => {
  const p = { paragraphs: [{ hash: "1", key: true }, { hash: "2", key: false }, { hash: "3", key: true, replaced: true },
    { hash: "4", key: true }, { hash: "5", key: true }] };
  assert.equal(nextMarkedParagraph(p, "1", new Set(["4"])), "5");
  assert.equal(nextMarkedParagraph(p, "5", new Set()), null);
});

test("next hint skips dismissed and changed ones", () => {
  assert.equal(stepHint([{}, {}, {}, {}], 0, 1, new Set([1, 2])), 3);
  assert.equal(stepHint([{}, {}], 1, 1, new Set()), null);
});

test("the pane follows Word: always on an underline click, on a cursor move only in the reading views, never mid-change", () => {
  assert.equal(shouldFollow({ view: "settings", busy: false, cause: "click" }), true);
  assert.equal(shouldFollow({ view: "settings", busy: false, cause: "cursor" }), false);
  assert.equal(shouldFollow({ view: "dashes", busy: false, cause: "cursor" }), false);
  assert.equal(shouldFollow({ view: "passage", busy: false, cause: "cursor" }), true);
  assert.equal(shouldFollow({ view: "passage", busy: true, cause: "click" }), false);
});
```

- [ ] **Step 2: Run** `node --test tests/js/logic.test.mjs`. Expected: FAIL (not exported).
- [ ] **Step 3: Implement the seven functions** with the signatures above.
- [ ] **Step 4: Run** `node --test tests/js/logic.test.mjs`. Expected: PASS.
- [ ] **Step 5: Commit** — `Add-in pane logic: page order, tab filters, next and previous, and when the pane follows Word`

---

### Task 4: logic.mjs — the meter, the ratio line, Details, and "clear" wording

**Files:**
- Modify: `src/provenance/addin/static/logic.mjs`
- Test: `tests/js/logic.test.mjs`

**Interfaces:**
- Consumes: `/scan` `thresholds` `{strong, flag, weak}` (Task 1).
- Produces:
  - `METER = { strong: [0, 0.35], mild: [0.35, 0.65], weak: [0.65, 0.82], clear: [0.82, 1] }` (0 = Strong end, 1 = Clear end; the flag line sits at 0.65).
  - `meterPosition(prob, T) -> number` — piecewise linear: `[T.strong,1]→[0.35,0]`, `[T.flag,T.strong]→[0.65,0.35]`, `[T.weak,T.flag]→[0.82,0.65]`, `[0,T.weak]→[1,0.82]`.
  - `meterModel(passage, T) -> {position, zone, label, changes, valueText}` — `zone` is the passage's group (`"cleared"` → `"clear"`; a passage whose `first_group` is strong/mild and whose score is now `<= T.flag` → `"clear"`); `position` = `meterPosition(score)` clamped to `METER[zone]`; when `progress != null` and `first_group` is strong/mild, `position = max(position, start + progress × (0.65 − start))` with `start` = `meterPosition(first_score)` clamped to `METER[first_group]`. `label`: `"Strong"`, `"Mild"`, `"Weak: under the line, but close"`, `"Clear"`. `changes`: `""` for a Weak-born passage or no progress; `"Your changes: N% of the way to clear"`; `"Your changes: cleared"` once `zone==="clear"` for a strong/mild-born passage. `valueText`: `label` plus `", N% of the way to clear"` when there is progress.
  - `ratioLine(p) -> string` — `"18× more common in AI text than in your writing"`, `"over 55× …"` when floored, `""` when `ratio == null`.
  - `detailsRows(p, T) -> [label, value][]` — `["Score now", "0.95"]`, `["Score at the scan", "0.97"]` (only when it differs), `["Flag line", "0.90"]`, `["Strong from", "0.95"]`, `["Passage", p.id]`, `["Paragraphs driving it", pinpointSummary(p) || "all of them"]`.
  - `rewriteLabel(rewrite) -> string` (signature change: one argument) — `"gets the passage to clear"` / `"moves the passage N% of the way to clear"` / `"lowers the passage's score"`.
  - `replacedText(res) -> string` (one argument) — `"Replaced. The passage is now clear. Recorded in the review log."` / `"Replaced. The passage has moved N% of the way to clear. Recorded in the review log."` / `"Replaced. Recorded in the review log."`.
  - `pinpointText`, `contextLabel`: same as today with "the cut-off" → "clear".
  - Removed: `numberLine`, `scoreChange`, `progressLine` (and their tests).

- [ ] **Step 1: Write the failing tests** (and delete the tests of the three removed functions; update the old `rewriteLabel`, `replacedText`, `pinpointText`, `contextLabel` expectations to the new copy):

```js
const T = { strong: 0.95, flag: 0.9, weak: 0.45 };

test("the meter places a passage in its group's zone, the flag line between Mild and Clear", () => {
  assert.equal(meterPosition(1, T), 0);
  assert.equal(meterPosition(0.9, T), 0.65);
  assert.equal(meterPosition(0, T), 1);
  const m = meterModel({ group: "mild", first_group: "mild", score: 0.88, first_score: 0.88, smoothed_only: true }, T);
  assert.equal(m.zone, "mild");
  assert.ok(m.position >= 0.35 && m.position <= 0.65);   // smoothed-only Mild stays in Mild
  assert.equal(m.changes, "");
  const w = meterModel({ group: "weak", first_group: "weak", score: 0.6, first_score: 0.6 }, T);
  assert.equal(w.label, "Weak: under the line, but close");
  assert.equal(w.changes, "");
});

test("when the score is flat at the top, the meter moves with the author's progress and agrees with Your changes", () => {
  const m = meterModel({ group: "strong", first_group: "strong", score: 0.99, first_score: 0.99, progress: 0.4 }, T);
  const start = meterPosition(0.99, T);
  assert.ok(Math.abs(m.position - (start + 0.4 * (0.65 - start))) < 1e-9);
  assert.equal(m.changes, "Your changes: 40% of the way to clear");
  assert.equal(m.valueText, "Strong, 40% of the way to clear");
});

test("a passage taken under the line reads Clear", () => {
  const m = meterModel({ group: "weak", first_group: "mild", score: 0.7, first_score: 0.92, progress: 1 }, T);
  assert.equal(m.zone, "clear");
  assert.equal(m.label, "Clear");
  assert.equal(m.changes, "Your changes: cleared");
});

test("the ratio shows once, in words; Details holds the decimals", () => {
  assert.equal(ratioLine({ ratio: 18.2, ratio_floored: false }), "18× more common in AI text than in your writing");
  assert.equal(ratioLine({ ratio: 55, ratio_floored: true }), "over 55× more common in AI text than in your writing");
  assert.equal(ratioLine({ ratio: null }), "");
  const rows = detailsRows({ id: "P-003", score: 0.95, first_score: 0.97, paragraphs: [] }, T);
  assert.deepEqual(rows.map((r) => r[0]), ["Score now", "Score at the scan", "Flag line", "Strong from", "Passage", "Paragraphs driving it"]);
});

test("rewrite labels and the after-Replace message say clear, never cut-off", () => {
  assert.equal(rewriteLabel({ clears: true }), "gets the passage to clear");
  assert.equal(rewriteLabel({ clears: false, toward: 0.38 }), "moves the passage 38% of the way to clear");
  assert.equal(rewriteLabel({ clears: false, toward: null }), "lowers the passage's score");
  assert.equal(replacedText({ clears: true }), "Replaced. The passage is now clear. Recorded in the review log.");
  assert.equal(replacedText({ clears: false, progress: 0.7 }), "Replaced. The passage has moved 70% of the way to clear. Recorded in the review log.");
});
```

- [ ] **Step 2: Run** `node --test tests/js/logic.test.mjs`. Expected: new tests FAIL.
- [ ] **Step 3: Implement** the functions above; remove the three retired ones. `taskpane.js` will not import them after Tasks 7–8; until then leave its imports compiling by removing their uses in this task only where they break module loading (imports of a missing export fail the whole module).
- [ ] **Step 4: Run** `node --test tests/js/logic.test.mjs` and `node --check src/provenance/addin/static/taskpane.js`. Expected: PASS, no syntax error.
- [ ] **Step 5: Commit** — `Add-in pane logic: one meter from Strong to Clear, the ratio once, decimals behind Details; "clear" replaces "cut-off"`

---

### Task 5: logic.mjs — badges, word diff, showing box, plain copy

**Files:**
- Modify: `src/provenance/addin/static/logic.mjs`
- Create: `tests/js/copy.test.mjs`
- Test: `tests/js/logic.test.mjs`

**Interfaces:**
- Consumes: states from `/suggestion-states` (Task 1).
- Produces:
  - `readyToReplace(passage, states, dismissed) -> boolean` — some paragraph with `key !== false`, not replaced, not dismissed, whose state is `ready` with `count > 0`.
  - `badgeFor(passage, states, dismissed, sendsText) -> {text, kind}`; kinds `done|off|ready|busy|queue|ask|none|""`. Precedence: decision kept → `"Kept"`; disclosed → `"Declared AI-assisted"`; Clear per `meterModel` zone (strong/mild-born, now under the line, or group `cleared`) → `"Clear"`; every marked paragraph dismissed → `"Dismissed"`; over the live marked paragraphs: sum of ready counts > 0 → `"1 rewrite ready"` / `"N rewrites ready"`; any running → `"Writing…"`; any pending → `"In queue (#k)"` with `k` = smallest `ahead` + 1; any on_request → `sendsText ? "Ask Claude" : "Ask for rewrites"`; any unavailable → `"Rewriter unavailable"`; any replaced → `"Replaced"`; all ready with count 0 → `"No rewrite: see why"`; else `{text: "", kind: ""}`.
  - `wordDiff(before, after) -> {op: "same"|"del"|"add", text}[]` — word-level LCS over tokens from `split(/(\s+)/)`, adjacent ops merged.
  - `opening(text, n = 90) -> string` — first `n` characters cut back to a word boundary, plus `"…"` when cut.
  - `showingWhere(passage, hash) -> string` — `"Chapter 3 · paragraph 2 of 4 in this passage"` (section omitted when absent; `"paragraph 1 of 1"` reads `"this passage's only paragraph"`).
  - `rewriterChip(settings) -> string` — `"Rewrites: Claude, text leaves this PC"` when `claude_opt_in`, else `"Rewrites: on this PC"`.
  - `REWRITER_CARDS = { local: { title: "On this PC", note: "Private, slow: minutes per paragraph" }, claude: { title: "Claude", note: "Fast; text leaves this PC; paid per use" } }`.
  - `COPY` object with `serviceDown`, `testMode`, `modelsDown`, `notInstalled`, `phrasesNotReady`, `expired`, `leftParagraph`, `editedParagraph`, `saveFirst`, `phraseHint` (the (i) text), `tables(n)`, `dashSummary(n)`, `dashDone(changed, missed)`. Exact strings:
    - `serviceDown`: "The review service on this PC isn't running. Start it the way the setup guide shows, then press Try again."
    - `testMode`: "The review service is running without its detector, so it cannot scan. Restart it the way the setup guide shows."
    - `modelsDown`: "The program that writes rewrites on this PC isn't running. Start it, then press Check again."
    - `notInstalled`: "not installed on this PC"
    - `phrasesNotReady`: "Phrase hints need your own writing samples and the AI samples; they appear once the service has loaded them."
    - `expired`: "The service restarted, so this scan expired; press Rescan."
    - `leftParagraph`: "Your cursor has left this paragraph."
    - `editedParagraph`: "You've changed this paragraph since the scan; these rewrites are for the old text. Rescan to check it."
    - `saveFirst`: "Save the document first: Keep and Replace are recorded against the file."
    - `phraseHint`: "A hint, not a finding: people use these too. Keep it if it is how you write; otherwise say it your own way."
    - `tables(n)`: "`n` passage(s) in tables were not checked closely and are not underlined." (with "passage"/"passages")
    - `dashSummary(n)`: "`n` change(s), each to the punctuation its sentence needs."
    - `dashDone(c, m)`: "Changed `c`." + (m ? " `m` could not be found (their paragraphs changed); Rescan." : "") + " Use Undo in Word to reverse."

- [ ] **Step 1: Write the failing tests** — in `logic.test.mjs`:

```js
test("each list item says where its rewrites stand", () => {
  const p = P("a", "strong", [1, 2]);
  assert.deepEqual(badgeFor(p, { "a-0": { state: "ready", count: 2 }, "a-1": { state: "pending", ahead: 2 } }, new Set(), false),
    { text: "2 rewrites ready", kind: "ready" });
  assert.equal(badgeFor(p, { "a-0": { state: "pending", ahead: 2 }, "a-1": { state: "pending", ahead: 5 } }, new Set(), false).text, "In queue (#3)");
  assert.equal(badgeFor(p, { "a-0": { state: "running" } }, new Set(), false).text, "Writing…");
  assert.equal(badgeFor(p, { "a-0": { state: "on_request" }, "a-1": { state: "on_request" } }, new Set(), true).text, "Ask Claude");
  assert.equal(badgeFor(p, { "a-0": { state: "on_request" }, "a-1": { state: "on_request" } }, new Set(), false).text, "Ask for rewrites");
  assert.equal(badgeFor(p, { "a-0": { state: "ready", count: 0 }, "a-1": { state: "ready", count: 0 } }, new Set(), false).text, "No rewrite: see why");
  assert.equal(badgeFor(p, {}, new Set(["a-0", "a-1"]), false).text, "Dismissed");
  assert.equal(badgeFor({ ...p, decision: "kept" }, {}, new Set(), false).text, "Kept");
  assert.equal(badgeFor({ ...p, group: "cleared" }, {}, new Set(), false).text, "Clear");
});

test("compare with original marks the words that changed", () => {
  assert.deepEqual(wordDiff("the shift came fast", "the shift arrived fast"),
    [{ op: "same", text: "the shift " }, { op: "del", text: "came" }, { op: "add", text: "arrived" }, { op: "same", text: " fast" }]);
  assert.deepEqual(wordDiff("same", "same"), [{ op: "same", text: "same" }]);
});

test("the showing box names the paragraph and quotes its opening", () => {
  const p = { section: "Chapter 3", paragraphs: [{ hash: "x" }, { hash: "y" }, { hash: "z" }, { hash: "w" }] };
  assert.equal(showingWhere(p, "y"), "Chapter 3 · paragraph 2 of 4 in this passage");
  assert.equal(showingWhere({ paragraphs: [{ hash: "x" }] }, "x"), "this passage's only paragraph");
  assert.equal(opening("one two three", 7), "one two…");
  assert.equal(opening("short"), "short");
});

test("the chip says where rewrites are written", () => {
  assert.equal(rewriterChip({ claude_opt_in: false }), "Rewrites: on this PC");
  assert.equal(rewriterChip({ claude_opt_in: true }), "Rewrites: Claude, text leaves this PC");
});
```

and `tests/js/copy.test.mjs`, which reads `taskpane.html`, `taskpane.js` and `logic.mjs` as text and asserts none contains `uv run`, `ollama pull`, `sources.yaml`, `(untested)` or `cut-off` (comments included, so the words do not creep back into strings).

- [ ] **Step 2: Run** `node --test tests/js/`. Expected: new tests FAIL (copy test fails on the current taskpane.js).
- [ ] **Step 3: Implement** the logic functions and `COPY`. Leave `copy.test.mjs` failing until Task 7–10 replace taskpane strings; it must pass at the end of Task 10.
- [ ] **Step 4: Run** `node --test tests/js/logic.test.mjs`. Expected: PASS.
- [ ] **Step 5: Commit** — `Add-in pane logic: a status badge for each passage, compare with original, the showing-in-Word box, and plain copy`

---

### Task 6: A local preview harness for the pane

Office.js only runs inside Word; to check the views at 320 px, by keyboard, and in dark mode without Word, build a throwaway harness **in the scratchpad (not committed)**.

**Files (scratchpad only):**
- `<scratchpad>/harness/serve.py` — serves `src/provenance/addin/static/` plus a copy of `taskpane.html` whose `office.js` tag is replaced by `office-stub.js`; answers `/api/*` from canned JSON (a scan with 3 passages in different groups and 4 phrase hints, written for the test with invented sentences; `/suggestion-states` with mixed states; `/suggestions` with 2 rewrites; `/settings`, `/models`, `/status`, `/progress`).
- `<scratchpad>/harness/office-stub.js` — `Office.onReady` resolves at once; `Office.context.document.url` = `"C:/fake.docx"` (toggle to `""` to see the save banner); `Office.context.requirements.isSetSupported` → false (no annotations); `Word.run` runs the callback with a fake context whose paragraphs are the canned texts and whose `select`, `insertText`, `sync` are no-ops; `Office.context.officeTheme` settable from the query string (`?dark=1`).

- [ ] **Step 1:** Write the two files; start the server with `preview_start` (add a `.claude/launch.json` entry in the scratchpad, not the repo, or run it in the background with Bash and open its URL in the browser pane).
- [ ] **Step 2:** Open the pane at 320 px (`resize_window` width 320) and confirm the current pane loads with the canned scan. Expected: the old single-page pane renders; this is the baseline.

No commit (scratchpad).

---

### Task 7: Views, frame, List view, theme

**Files:**
- Modify: `src/provenance/addin/static/taskpane.html` (rewrite body), `taskpane.css` (rewrite), `taskpane.js`

**Interfaces:**
- Consumes: Tasks 3–5 functions; `/suggestion-states`, `thresholds`.
- Produces (in `taskpane.js`, used by Tasks 8–10):
  - Views are `<section class="view" id="view-list|view-passage|view-phrase|view-dashes|view-settings">`, each with `<h2 tabindex="-1">` and its own `<div class="msg" aria-live="polite">`.
  - `showView(name: string, {focus = true} = {})` — hides the others, records `S.view`, focuses the view's `h2` (`preventScroll`); Settings remembers `S.backFrom`.
  - `viewMessage(name, text, kind = "muted")` — writes the view's `.msg`.
  - `S.states` (latest `/suggestion-states`), `S.readyOnly`, `S.listScroll`, `S.lastOpened` (passage id for Back focus).
  - `renderList()`; `backToList()` restores `S.listScroll` and focuses the item `[data-id=S.lastOpened]`.

- [ ] **Step 1: HTML** — a sticky `<header id="bar">` with the chip button `#chip` and gear button `#gear` (aria-label "Settings"); `#list-head` (Scan/Rescan, `#summary` role=status, `#rw-line` + bar, `#save-banner`), `#nav` (Back / position / Next) shown in passage and phrase views. List view: tabs (buttons with `aria-pressed`), the Ready-to-replace checkbox with its count, `#items`, the bottom notes (tables, unmatched, "Remove all underlines"). Remove the old `#detail`, `#pop`, footer and `#settings` blocks (Settings markup moves in Task 10).
- [ ] **Step 2: CSS** — custom properties for every colour (`--bg`, `--fg`, `--muted`, `--line`, `--accent`, `--strong`, `--mild`, `--weak`, `--clear`, `--info-bg`, `--warn-bg`, `--error-bg`) with a `.dark` palette on `<html>`; group colours keep 3:1 against both backgrounds. Sticky header. Buttons `flex-wrap`. `:focus-visible` outlines. No fixed widths over 320 px.
- [ ] **Step 3: JS** — `showView`, `viewMessage`; theme: on ready, read `Office.context.officeTheme?.bodyBackgroundColor`, set `.dark` when its luminance < 0.4, else follow `matchMedia("(prefers-color-scheme: dark)")`. List: `visiblePassages` + `badgeFor` per item (dot with a visually hidden group name, section, `opening` excerpt, badge), the Phrases tab (hints with sentence context and the "Fix all N em dashes…" button that opens `view-dashes`), "Nothing flagged" / "Nothing in this group" empty states. Polling: one `/progress` + `/suggestion-states` call every 5 s while anything is pending or running; re-render the list only when the states JSON changed. Scan result → `#summary` only (`scanSummary`); errors from Scan go to `#summary` with `COPY.serviceDown` on a failed fetch, plus a Try again button. `#save-banner` shows `COPY.saveFirst` when `Office.context.document.url` is empty, checked at load and at each scan. Status check at load uses `COPY.serviceDown` / `COPY.testMode`. Tables note uses `COPY.tables`.
- [ ] **Step 4: Verify** — `node --check src/provenance/addin/static/taskpane.js`; `node --test tests/js/logic.test.mjs` PASS; in the harness at 320 px: list renders in page order, tabs filter, Ready-to-replace narrows and counts, badges show, empty scan shows "Nothing flagged", keyboard Tab reaches every tab and item, Enter opens nothing yet (Task 8) without errors, `?dark=1` switches the palette, empty `url` shows the banner.
- [ ] **Step 5: Commit** — `Add-in pane: views that swap; a list in page order with a status on every passage and a Ready-to-replace filter; colours follow Word's theme`

---

### Task 8: Passage view

**Files:**
- Modify: `taskpane.html` (passage view markup), `taskpane.css`, `taskpane.js`

**Interfaces:**
- Consumes: `showView`, `viewMessage`, `S.states` (Task 7); `meterModel`, `ratioLine`, `detailsRows`, `rewriteLabel`, `replacedText`, `wordDiff`, `showingWhere`, `opening`, `nextMarkedParagraph`, `stepIn`, `positionText`, `shouldFollow`, `COPY`, `cardKey` (Tasks 3–5).
- Produces: `openPassage(hash, {select, cause})`; `S.current` (hash), `S.busy` (true while Replace / decide / Use / Change all writes).

- [ ] **Step 1: Markup and render** — nav row (`< Back to list`, `positionText`, `Next >`, disabled at the ends); the Showing box (`showingWhere`, quoted `opening(para.text)`, prev/next paragraph buttons, `[Show it in Word]`), with `.stale` (grey) and `.edited` states; heading = group name; `ratioLine`; meter: `<div role="meter" aria-valuemin="0" aria-valuemax="100" aria-valuenow=round(position×100) aria-valuetext=valueText>` with zone labels Strong / Mild / ┃ / Clear, the Weak band shaded and labelled, marker at `position`; `changes` line; `<details>` Details with `detailsRows`; Why line with an (i) `<details>` holding the passage `tip`; rewrites as `<details class="rewrite">` (first open; opening one closes the others via the `toggle` event), summary = `Rewrite n · rewriteLabel(r)`, body = text, `[Replace paragraph N with this]`, `Compare with original` toggle rendering `wordDiff` with `<del>`/`<ins>`; other body states as in the spec (`waitingText`, `suggestButton` with its note, unavailable + Try again, `noRewriteText`, replaced, decided, cleared); `[Dismiss paragraph N for now]`; "Your decision (whole passage)" with Keep / Declare. Redraw only when `cardKey` or the passage's own state changed (keep the current rule).
- [ ] **Step 2: Navigation and Word** — list item, Next, prev/next paragraph and Show in Word call `openPassage(hash, {select: true})`, which selects the whole paragraph (`p.select("Select")`) and sets `S.selfSelect`. Underline click → `openPassage(h, {select: false, cause: "click"})` only if `shouldFollow`. Selection change: if `shouldFollow({cause: "cursor"})` and the cursor is in another flagged, undismissed paragraph → open it; if the cursor is elsewhere while the passage view is open → add `.stale` with `COPY.leftParagraph` and `[Show it in Word]`; if the cursor is in the shown paragraph and its hash differs from `S.current` → `.edited` with `COPY.editedParagraph` and every Replace button disabled. A Next press uses `visiblePassages` with the current tab and filter. Back to list → `backToList()`.
- [ ] **Step 3: Actions** — Replace / Keep / Declare / Ask / Try again set `S.busy` while they run and report through `viewMessage("passage", …)`; after Replace, the message is `replacedText(res)` plus `[Next marked paragraph >]` (`nextMarkedParagraph`, else the next passage in the list). Dismiss adds the hash to `S.dismissed`, removes its underline, shows "Dismissed. [Undo]"; Undo removes it from the set and calls `mark([hash])`. Any 410 → `viewMessage(view, COPY.expired, "error")`. Remove the old `#detail` rendering code, `numberLine`/`scoreChange`/`progressLine` uses, and `#status` writes from these actions.
- [ ] **Step 4: Verify** — `node --check`; logic tests PASS; harness at 320 px: open from list → heading focused, Showing box quotes the paragraph, meter and Details render, one rewrite open at a time, Compare shows del/ins, Replace message and Next marked paragraph button appear in the view, Dismiss/Undo, Back returns focus to the item, Next/Back disabled at the ends, screen-reader names (read_page shows `meter` with its value text).
- [ ] **Step 5: Commit** — `Add-in pane: a passage view that names the paragraph it shows, follows Word, offers one rewrite at a time with a comparison, and reports each action where it happened`

---

### Task 9: Phrase hint view, em-dash preview, Word's card, no hover pop-up

**Files:**
- Modify: `taskpane.html`, `taskpane.css`, `taskpane.js`
- Modify: `src/provenance/addin/static/manifest.template.xml` (`Card.PhraseSubtitle`)
- Test: `tests/test_addin_install.py` (manifest string)

**Interfaces:**
- Consumes: Task 7 view helpers; `stepHint`, `opening`, `COPY`, `shouldFollow`.
- Produces: `openHint(k, {select, cause})`; `openDashes()`.

- [ ] **Step 1: Failing test** in `tests/test_addin_install.py`: the written manifest's `Card.PhraseSubtitle` value is `"Options are in the Provenance pane"`. Run it; expected FAIL.
- [ ] **Step 2: Phrase view** — nav row with `positionText` over the hint list and `Next hint >` (`stepHint` skipping dismissed and done); Showing box quoting the sentence with the phrase marked and `[Show in Word]` (selects the exact words); heading "Phrasing common in AI text" with an (i) `<details>` holding `COPY.phraseHint`; `phraseLine`; options as a list with buttons `Use "…"`; `[Suggest versions of this sentence]` → versions as one-open `<details>` like rewrites, each `Use this version`; `[Remove this mark]`. Keep the versions job id per hint (`S.contextJobs: Map<k, job>`): returning to a hint whose versions are still being written, or are ready, shows them again. After a Use: `viewMessage("phrase", ✓ Changed to "…".)` and `[Next hint >]`. Remove `showPop`, `hidePopSoon`, `#pop` and the list's mouseover handlers. In `markPhrases`, `suggestions: []` for phrase critiques (passage critiques already have none).
- [ ] **Step 3: Em-dash preview** — `view-dashes`: heading "Fix em dashes", `COPY.dashSummary(n)`, a list of `<details>` items (summary `before → after` excerpt built from the hint's sentence and its first option; opening one selects that dash in Word), `[Change all n]` and `[Cancel]` (Back to list). Change all sets `S.busy`, runs the existing `swapAlternative` loop and reports `COPY.dashDone`.
- [ ] **Step 4: Manifest** — `Card.PhraseSubtitle` → `Options are in the Provenance pane`. Try leaving `popupOptions` out of the critiques in a Word check (author's checklist); keep it if Word requires it.
- [ ] **Step 5: Verify** — install test PASS (log file); `node --check`; harness: hint nav, Use message + Next hint, versions one at a time, dash preview counts and Change all message; no hover pop-up.
- [ ] **Step 6: Commit** — `Add-in pane: a phrase-hint view with the words shown and one next step, an em-dash preview with a count, and changes made only in the pane`

---

### Task 10: Settings view and the rewriter chip

**Files:**
- Modify: `taskpane.html`, `taskpane.css`, `taskpane.js`
- Test: `tests/test_addin_api.py` (existing Claude opt-in tests must still pass unchanged)

**Interfaces:**
- Consumes: `REWRITER_CARDS`, `rewriterChip`, `usageLine`, `COPY` (Task 5); `showView` (Task 7).

- [ ] **Step 1: Markup** — `view-settings`: `< Back`; h2 "Settings"; fieldset "Where rewrites are written" with two radio cards (`name="where"`, values `local`/`claude`), each with title, note and its own model `<select>` (local: models of kind `local`, a missing current one labelled `COPY.notInstalled`; claude: the Claude models); the existing confirm box (notice, excerpts tick, key entry / saved key, `I understand, use Claude` / `Cancel`) placed under the Claude card; `[Check again]` beside `COPY.modelsDown` when `/models` has an error; fieldset "How strict the scan is" with three radios (strict/balanced/sensitive, copy from today's select) and "Takes effect on the next scan."; the undated-documents tick; `[Remove all underlines from the document]`; `usageLine`; its own `.msg`.
- [ ] **Step 2: Behaviour** — gear and chip open Settings (`S.backFrom` = current view; Back returns there and restores its focus target). Choosing the local card or a local model saves `{rewriter: name}` at once. Choosing the Claude card or a Claude model opens the confirm box and changes nothing; Cancel sets the radio and select back to the current rewriter; confirm posts exactly today's body (`rewriter`, `acknowledged_notice: true`, `send_excerpts_to_claude`, `api_key`). The chip updates from the `/settings` answer only. An underline click while Settings is open discards an unconfirmed Claude choice (radio back to current). Scan reads the sensitivity radio.
- [ ] **Step 3: Verify** — run `uv run pytest tests/ -v -rfE > "<scratchpad>/pytest_t10.txt" 2>&1`, read the tail: all PASS (the strictness tests `test_claude_opt_in_needs_the_notice_and_a_key`, `test_choosing_claude_needs_the_caveats_confirmed_and_a_key_once` unchanged). `node --test tests/js/` PASS, including `copy.test.mjs`. Harness: radios by keyboard (arrow keys), confirm box appears only for Claude, chip unchanged until confirm, Back returns to the view it came from.
- [ ] **Step 4: Commit** — `Add-in pane: Settings as its own view, the rewriter as two clear choices, and a label on every view saying where rewrites are written`

---

### Task 11: Final check and hand-over

- [ ] **Step 1:** `uv run pytest tests/ -v -rfE > "<scratchpad>/pytest_final.txt" 2>&1` (background); read the tail. Expected: all pass.
- [ ] **Step 2:** `node --test tests/js/` Expected: all pass.
- [ ] **Step 3:** Harness pass of every view at 320 px, light and dark, keyboard only; screenshot each view and send them to the author.
- [ ] **Step 4:** Leave a hand-over note in the shared notes folder listing the in-Word checks from the spec ("What the author checks in Word") and anything the harness could not cover (annotations, selection events, Word's card, the real theme).
