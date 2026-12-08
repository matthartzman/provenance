# Passage rewrites and Create rewrites for all: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Offer rewrites for a whole passage (combined drafts first, a one-go rewrite as an option), grade every Replace against the passage as it is in Word now, and let the author create rewrites for all in the background with a time estimate, keep-awake and a Windows notification.

**Architecture:** The queue (`rewrite.py`) keeps each paragraph's vetted drafts, gains a pure `combine` function and a whole-passage job kind, and runs a "create all" run with Stop, pause-on-failure and an end hook. The API (`api.py`) adds passage-level reads, requests and a several-paragraph replace, and sends the passage as it is now through every Replace. A small `notify.py` holds the two Windows calls. The pane (`logic.mjs` for copy and models, `taskpane.js/html/css` for wiring) adds the "Rewrites for this passage" section and the list-header run.

**Tech Stack:** Python 3 stdlib (http.server, threading, ctypes, subprocess), vanilla ES modules, Office.js WordApi 1.7. Tests: pytest, `node --test`.

**Spec:** `docs/superpowers/specs/2026-12-08-passage-rewrites-design.md`

## Global Constraints

- Never loosen a gate: `MIN_RAW_GAIN = 0.05` applies unchanged to a combined set and a whole-passage rewrite; `vet` applies to every paragraph of either.
- Nothing leaves the PC unless the author asks, on a screen that says so. Create rewrites for all is refused (400) and not offered when `queue.on_request_only` (Claude). Under Claude, passage requests name what leaves: "Ask Claude to rewrite these N paragraphs" / "Sends these N paragraphs to Anthropic; they leave this PC."
- Exact copy: list button "Create rewrites for all: {n} paragraphs, {about} on this PC" (before any timing: "Create rewrites for all: {n} paragraphs, a few minutes each on this PC").
- No new dependencies, no build step. 320 px, keyboard, screen reader; colours from CSS variables; live regions never announce a ticking clock.
- Public repo: no manuscript text or titles in commits, tests or fixtures.
- pytest with `-v -rfE`, output redirected to `<scratchpad>/pytest_<label>.txt 2>&1`, long runs in the background; JS: `node --test tests/js/*.test.mjs`.
- Commits end with the `Co-Authored-By:` line the executing session is given; no model names in subjects.

## Review Focus

1. **Weak passage targets.** A Weak-at-scan passage's combination aims for Clear (score below `0.5 * cutoff`), never "under the line", which it already is. Pinned in Task 4.
2. **A neighbour edited, then a Replace.** The rewrite is graded against the passage as it is now; if it no longer lowers it by `MIN_RAW_GAIN`, nothing changes in Word or the log. Pinned in Task 1.
3. **A set replace that fails partway in Word.** Already-swapped paragraphs are put back and nothing is logged. The server logs only on the second call, after Word succeeded. Pinned in Tasks 5 and 10.
4. **The rewriter dies mid-run.** The run pauses (not "done"), keep-awake is released, one "stopped" notification, Resume shown. Pinned in Task 7.
5. **A rescan during a run.** Waiting paragraphs of that document no longer present are withdrawn; author requests still go first. Pinned in Task 7.

---

### Task 1: Every Replace graded against the passage as it is now

**Files:**
- Modify: `src/provenance/addin/api.py` (`replace`, `_rescore`, new `_now_texts`)
- Modify: `src/provenance/addin/static/taskpane.js` (`replace`, new `passageNow`)
- Modify: `src/provenance/addin/static/logic.mjs` (new `passageNowIndexes`)
- Test: `tests/test_addin_api.py`, `tests/js/logic.test.mjs`

**Interfaces:**
- Produces: `Api._now_texts(p: dict, now: dict) -> list[str]`. `now` maps a paragraph's `pos` (as a string or int) to its current Word text. The result is `p["texts"]` with those positions replaced; unmatched blocks keep their scanned text.
- Produces: `/replace` body gains optional `passage_now: {pos: text}`. New 409 message constant `CHANGED_AROUND` (copy below).
- Produces: `passageNowIndexes(passage, hashes: string[], texts: string[]) -> {pos: wordIndex} | null`, in logic.mjs. `hashes`/`texts` are the document's paragraphs now. Paragraphs whose hash is still there (`nearestIndex` to `word_index`) are anchors, and all anchors must have moved by the same amount; with no anchor, accept shift 0 only if every paragraph at its old index is an `editedVersionOf` its scanned text. Otherwise null (paragraphs were added or removed): the Replace is refused with "Paragraphs were added or removed in this passage. Scan the whole document again."

- [ ] **Step 1: Write the failing tests**

```python
def test_a_replace_is_graded_against_the_passage_as_it_is_now(service, book_docx):
    # setup as _with_a_qualifying_rewrite: a passage of >= 2 paragraphs, one with a qualifying rewrite
    # passage_now gives a neighbour new text that pushes the passage score up so the rewrite no longer lowers it by MIN_RAW_GAIN
    status, out = call(base + "/replace", {..., "passage_now": {str(other_pos): much_longer_text}})
    assert status == 409 and "Your edits elsewhere in this passage" in out["error"]
    assert ledger unchanged and stored passage texts unchanged

def test_a_replace_after_a_harmless_neighbour_edit_scores_the_passage_as_it_is(service, book_docx):
    status, out = call(base + "/replace", {..., "passage_now": {str(other_pos): slightly_changed_text}})
    assert status == 200
    assert out["score"] == round(eng.passage_score(expected_texts_with_both_changes), 3)
    assert api.engine.scans[sid]["passages"][pid]["texts"][other_pos] == slightly_changed_text
```

```js
test("the passage now is found by the paragraphs left unchanged, and not when one was added or removed inside it", () => {
  const passage = { paragraphs: [{ hash: "a", text: "one two three four", word_index: 0, pos: 0 },
    { hash: "b", text: "five six seven eight", word_index: 1, pos: 1 }, { hash: "c", text: "nine ten eleven twelve", word_index: 2, pos: 2 }] };
  const t = (...h) => h.map(() => "x");
  assert.deepEqual(passageNowIndexes(passage, ["z", "a", "B", "c"], t(1, 2, 3, 4)), { 0: 1, 1: 2, 2: 3 });  // b edited, one added above
  assert.equal(passageNowIndexes(passage, ["a", "b", "new", "c"], t(1, 2, 3, 4)), null);                  // one added inside
});
```

FakeScorer scores by content. Pick neighbour texts that move the fake score as needed, and write that choice down in the test's comment.

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/test_addin_api.py -v -rfE -k "as_it_is" > <scratchpad>/pytest_t1_red.txt 2>&1`, then `node --test tests/js/*.test.mjs`
Expected: FAIL. The first test gets 200 instead of 409. In JS, `passageNowIndexes` is not exported.

- [ ] **Step 3: Implement**

In `replace`:
1. Build `now = self._now_texts(p, body.get("passage_now") or {})`.
2. If `now != p["texts"]`, re-run `qualify(self.engine, now, para["pos"], text, score_now, cutoff, raw_now, cut_raw)`. Here `score_now, raw_now = engine.passage_both(now)`. If it returns None, return `409, {"error": CHANGED_AROUND}` before touching the ledger.
3. Pass `now` into `_rescore`, which takes the base texts as a parameter instead of reading `p["texts"]`.
4. Log `score_before` as the score of `now`.
5. Store `p["texts"]` with both the neighbours' and the target's new texts.

`CHANGED_AROUND = "Your edits elsewhere in this passage changed what this rewrite does: it no longer lowers the score. Scan this passage again for rewrites of it as it is now."`

In the pane, `replace()` reads Word's paragraphs once and sends `passage_now`. That is the text at each `passageNowIndexes` index, skipping the target; a null result refuses the Replace with the message above.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_addin_api.py -v -rfE > <scratchpad>/pytest_t1.txt 2>&1`; `node --test tests/js/*.test.mjs`
Expected: PASS; no existing test regresses.

- [ ] **Step 5: Commit** (message: "Add-in: a Replace is graded against the passage as it is in Word now")

---

### Task 2: Scan this passage again

**Files:**
- Modify: `src/provenance/addin/core.py` (extract the per-passage body of `_pinpoint_all` as `Engine.pinpoint_one`)
- Modify: `src/provenance/addin/api.py` (`POST /rescan-passage`; `replace` marks its 409 `CHANGED_AROUND` with `rescan_passage`)
- Modify: `src/provenance/addin/rewrite.py` (`RewriteQueue.enqueue`)
- Modify: `src/provenance/addin/static/taskpane.js`, `logic.mjs`
- Test: `tests/test_addin_api.py`, `tests/test_addin_rewrite.py`, `tests/js/logic.test.mjs`

**Interfaces:**
- Consumes: `Api._now_texts`, `passageNowIndexes` (Task 1).
- Produces: `Engine.pinpoint_one(p: dict, sensitivity: str, score_fn=None) -> None`. It sets `p["spread"]` and each paragraph's `without/drop/key/toward` exactly as a scan does (Weak, cleared or one-paragraph passages: all key). `_pinpoint_all` calls it and keeps counting progress; `/rescan-passage` never touches `_progress`.
- Produces: `POST /rescan-passage {scan_id, passage_id, passage_now: {pos: text}}` returning
  `{"passage": {"id", "group" ("cleared" below half the line), "score", "ratio", "ratio_floored", "progress", "spread", "reasons": [], "tip": "", "paragraphs": [{"old_hash", "hash", "text", "pos", "key", "drop", "toward", "replaced"}]}, "phrases": [phrase hits for these paragraphs, as /scan returns them but with "pos" instead of "word_index"]}`.
  - 410 for an expired scan, 404 for an unknown passage.
  - Score, group and progress follow the same rule as `_rescore` (progress from the passage's `start_raw`). Share one helper.
  - Updates the stored passage and its paragraphs' text and hash (`replaced` cleared on a paragraph whose text changed). Records nothing in the review log; a Keep or Declare answer stays.
  - Calls `queue.enqueue([passage], cutoff)`: unchanged paragraphs keep their jobs, changed ones are queued by the usual rules (nothing starts under Claude).
- Changes: `enqueue` no longer overwrites `texts`/`original` on a ready job that has rewrites, so `_regrade_if_stale` sees the passage changed and grades them again. (Today a rescan overwrites them first and the old figures stay.)
- Produces: `passageNowIndexes` is also what the button uses; when it returns null the pane says "Paragraphs were added or removed in this passage. Scan the whole document again." and offers Rescan.
- Pane: a `[Scan this passage again]` button in the `CHANGED_AROUND` message and in the edited-paragraph warning (`COPY.editedParagraph` becomes "You've changed this paragraph since the scan; these rewrites are for the old text."). After the answer: re-key `S.byHash`, replace this passage's phrase hints, `removeMarks`/`mark`, drop `S.sugg` for its paragraphs, `renderAll`, `renderPassage`, then the message "Scanned this passage again: it is now {zone label}." with `S.busy` held throughout.

- [ ] **Step 1: Write the failing tests**
  - `test_scanning_a_passage_again_scores_the_text_as_it_is_now`: edit one paragraph; `score == round(eng.passage_score(now), 3)`, the paragraph's new hash comes back with its `old_hash`, the ledger file is unchanged.
  - `test_scanning_a_passage_again_leaves_the_scan_progress_alone`: `eng.scan_progress()["phase"]` is still `"done"`.
  - `test_a_ready_rewrite_is_graded_again_after_its_passage_is_scanned_again` (also after a full second `/scan`): the job's rewrite scores match `passage_score` with the edited neighbour.
  - JS `passageNowIndexes` cases are in Task 1; here add `rescanText(zone)` giving the message above.
- [ ] **Step 2: Run** `uv run pytest tests/test_addin_api.py tests/test_addin_rewrite.py -v -rfE -k "again" > <scratchpad>/pytest_scan_passage_red.txt 2>&1`. Expected: FAIL (404 Not found; stale rewrite score).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** both files and `node --test tests/js/*.test.mjs`. Expected: PASS.
- [ ] **Step 5: Commit** ("Add-in: scan one passage again after editing it")

---

### Task 3: Each paragraph keeps its vetted drafts

**Files:**
- Modify: `src/provenance/addin/rewrite.py` (`RewriteQueue._do`, new `drafts`)
- Test: `tests/test_addin_rewrite.py`

**Interfaces:**
- Produces: `job["drafts"]: list[str]`, the candidates that passed `vet`, stored on ready jobs (an empty list otherwise). The job also records the rewriter that wrote them (`job["rewriter"]`, already set in `_take`).
- Produces: `RewriteQueue.drafts(h: str) -> list[str]`, a copy. It is `[]` unless the job is ready.

- [ ] **Step 1: Write the failing test** `test_a_paragraph_keeps_its_vetted_drafts_even_when_none_qualifies_alone`.
  - Reply "a long reply that does not lower anything at all here" (FakeEngine: longer means higher), so nothing qualifies.
  - Expect `q.get(h)["rewrites"] == []` and `q.drafts(h) == ["a long reply that does not lower anything at all here"]` (the two temperatures give the same text, de-duplicated).
  - Add a second case where `q.vet` refuses everything: `q.drafts(h) == []`.
- [ ] **Step 2: Run** `uv run pytest tests/test_addin_rewrite.py -v -rfE -k vetted_drafts > <scratchpad>/pytest_t2_red.txt 2>&1`. Expected: FAIL, `AttributeError: drafts`.
- [ ] **Step 3: Implement.** In `_do`, put `"drafts": kept` into the ready update and `"drafts": []` into the unavailable ones. Add `drafts`.
- [ ] **Step 4: Run** the whole rewrite test file. Expected: PASS.
- [ ] **Step 5: Commit** ("Add-in: each paragraph keeps its vetted drafts for combining")

---

### Task 4: Combine the drafts of a passage

**Files:**
- Modify: `src/provenance/addin/rewrite.py` (new `combine`, `target_for`)
- Test: `tests/test_addin_rewrite.py`

**Interfaces:**
- Produces: `target_for(score: float, cutoff: float) -> tuple[str, float]`. It returns `("line", cutoff)` when `score > cutoff`, else `("clear", 0.5 * cutoff)`.
- Produces: `combine(engine, texts: list[str], options: list[tuple[int, str, list[str]]], cutoff: float) -> Optional[dict]`.
  - `options` holds `(pos, hash, drafts)` for each paragraph of the passage.
  - It returns `{"paragraphs": [{"pos", "hash", "text"}] (in page order), "score": float, "reaches": "line"|"clear"|None, "toward": float|None, "target": "line"|"clear"}` or None.
  - Raw scores come from `engine.passage_both` if present, else `(score, score)`. The target raw score comes from `engine.logit_at(target_p)` if present, else `target_p`.
  - `toward = min(1, (raw0 - raw) / (raw0 - target_raw))`, rounded to 2 places; None if `raw0 <= target_raw`.

Algorithm (from the spec, recorded here because the signature doesn't fix it):

```
raw0 = raw(texts)
best = {}                                # pos -> (gain, hash, draft)
for pos, h, drafts in options:
    for d in drafts: g = raw0 - raw(texts with pos=d); keep the largest g > 0
order = sorted(best by gain desc, then pos)
chosen, last = [], None
for item in order:
    chosen.append(item); last = score_and_raw(texts with all chosen swapped)
    if last.score <= target_p: return offer(chosen, last, reaches=target)
if chosen and raw0 - last.raw >= MIN_RAW_GAIN: return offer(chosen, last, reaches=None)
return None
```

- [ ] **Step 1: Write the failing tests.** Use a FakeEngine whose score is the passage's word count / 20.
  - `test_combine_offers_the_smallest_set_that_gets_a_flagged_passage_under_the_line`: two drafts together are enough and a third is not needed. The expected offer has exactly the two highest-gain paragraphs, `reaches == "line"`.
  - `test_combine_aims_a_weak_passage_at_clear_not_the_line`: start below the cutoff and above half of it. One draft gets it under the line but not under half. The offer needs a second draft, with `target == "clear"`.
  - `test_combine_leaves_out_drafts_that_do_not_help`: a draft longer than its original never appears.
  - `test_combine_offers_nothing_below_the_minimum_gain`: helpful drafts whose combined raw gain is < `MIN_RAW_GAIN`, and none reaches the target, give `None`.
  - `test_combine_offers_the_full_helpful_set_when_nothing_reaches_the_target`: `reaches is None`, the set holds every helpful paragraph, and `toward` is between 0 and 1.
- [ ] **Step 2: Run** `-k combine`. Expected: FAIL, ImportError.
- [ ] **Step 3: Implement** `target_for` and `combine` as above.
- [ ] **Step 4: Run** the rewrite test file. Expected: PASS.
- [ ] **Step 5: Commit** ("Add-in: combine a passage's drafts into the smallest set that reaches its target")

---

### Task 5: Passage-level read, request and several-paragraph replace (service)

**Files:**
- Modify: `src/provenance/addin/api.py` (routes, `passage_rewrites`, `prioritise_passage`, `replace_set`, `replace_set_logged`, `suggestion_states`)
- Modify: `src/provenance/addin/rewrite.py` (`RewriteQueue.prioritise_many`)
- Test: `tests/test_addin_api.py`

**Interfaces:**
- Consumes: `combine`, `target_for` (Task 4); `RewriteQueue.drafts` (Task 3); `_now_texts` (Task 1).
- Produces: `RewriteQueue.prioritise_many(hashes: list[str]) -> int`. It queues them in the order given, ahead of non-priority work, and returns how many were queued.
- Produces: `GET /passage-rewrites?scan_id&passage_id` returns:
  - `{"written": int, "total": int, "to_write": [hash], "combo": combine-result|null, "whole": whole-state (Task 6; until then null), "seconds_per_paragraph": float|null, "sends_text": bool}`.
  - `total` counts the passage's paragraphs that are neither replaced nor dismissed. A paragraph counts as written when its job is ready.
  - The combo is cached in `stored["combos"][passage_id]`, keyed by `(tuple(p["texts"]), tuple(sorted(ready hashes)))`, so a poll does no scoring unless something changed.
- Produces: `POST /prioritise-passage {scan_id, passage_id}` returns `{"queued": n}`. It covers every paragraph in `to_write`, in page order.
- Produces: `POST /replace-set {scan_id, passage_id, source: "combo"|"whole", expect: [hash], passage_now: {pos: text}}`. This checks only.
  - It recomputes the offer against `_now_texts`.
  - It returns 409 `"This offer changed since it was shown; look at it again."` if the offer's hashes are not equal to `expect`, or the offer is now None.
  - It returns 409 `STALE` if any `expect` paragraph's text in `passage_now` is not its scanned text.
  - On success it returns `200 {"token": str, "paragraphs": [{"hash", "text"}]}` and changes nothing.
- Produces: `POST /replace-set-done {scan_id, passage_id, token}`. Called after Word swapped every paragraph:
  - It logs each paragraph with `record_replace`. `score_before` is the passage score before the swap; `score_after` is the score with the whole set in.
  - It updates the stored passage (texts, score, group, progress, the paragraphs' text, hash and `replaced`) and drops the cached combo.
  - It returns `{"score", "group", "progress", "clears", "paragraphs": [{"hash", "new_hash", "text"}], "ledger_id"}`.
  - Tokens are single-use and kept in memory for 10 minutes. An unknown token gives 409 `"Nothing to record; Scan again."`.
- Produces: `/suggestion-states` gains `"passages": {passage_id: "ready"}`, for passages whose cached combo (or whole rewrite) is ready. It is computed only from cached combos, so a poll never scores. Combos are computed when a passage's ready set changes: in `passage_rewrites`, and in a queue completion callback `queue.on_ready(h)` that marks the passage's cache entry dirty.

- [ ] **Step 1: Write the failing tests.** Use a passage with at least 2 paragraphs from `book_docx`. Set `queue.factory` so drafts shorten each paragraph. With Cal scoring everything 0.99, you need an engine whose score falls with length: use `FakeScorer`'s behaviour, or monkeypatch `eng.passage_both` in the test.
  - `test_asking_for_a_passage_queues_every_paragraph_without_drafts_in_page_order`
  - `test_the_passage_read_offers_combined_drafts_once_its_paragraphs_are_written`
  - `test_a_set_replace_checks_then_logs_only_after_word_succeeded`: the first call leaves the ledger unchanged; the second logs one `replaced` per paragraph, and the stored passage carries the new hashes.
  - `test_a_set_replace_refuses_when_one_paragraph_changed_and_replaces_none`
  - `test_a_set_replace_refuses_when_the_offer_changed_since_it_was_shown`
  - `test_the_list_states_say_which_passages_have_a_passage_rewrite_ready`
- [ ] **Step 2: Run** `-k "passage or set_replace"` into `pytest_t4_red.txt`. Expected: FAIL, 404 Not found.
- [ ] **Step 3: Implement** the routes and `prioritise_many`.
- [ ] **Step 4: Run** `tests/test_addin_api.py tests/test_addin_rewrite.py` into `pytest_t4.txt`. Expected: PASS.
- [ ] **Step 5: Commit** ("Add-in service: rewrites for a whole passage from its paragraphs' drafts, and a several-paragraph replace")

---

### Task 6: Rewrite the whole passage in one go (service)

**Files:**
- Modify: `src/provenance/addin/rewrite.py` (new `whole_prompt`, `split_paragraphs`; passage jobs in `RewriteQueue`)
- Modify: `src/provenance/addin/api.py` (`POST /rewrite-passage`; `whole` in `/passage-rewrites`; `source: "whole"` in `/replace-set`)
- Test: `tests/test_addin_rewrite.py`, `tests/test_addin_api.py`

**Interfaces:**
- Produces: `whole_prompt(paragraphs: list[str], excerpts: list[str]) -> str`. It uses `INSTRUCTIONS`, the excerpts as in `rewrite_prompt`, and then:
  - `"The passage has {n} paragraphs, separated by blank lines. Return exactly {n} paragraphs, separated by blank lines, each about the same length as the one it replaces."`;
  - then `"PASSAGE:\n" + "\n\n".join(paragraphs)`.
- Produces: `split_paragraphs(reply: str, n: int) -> Optional[list[str]]`. It runs `tidy`, splits on blank lines, and strips each part. It returns None unless there are exactly `n` non-empty parts.
- Produces: `RewriteQueue.ask_passage(key: str, paras: list[dict], texts: list[str], original: float, cutoff: float) -> None`.
  - `key = "P:" + sha1("|".join(hashes))[:16]`; `paras` are `{"hash", "pos", "text"}`.
  - It creates or re-queues a job with `kind="passage"` and priority, using the same `pending/running/ready/unavailable` states and the cache file `_cache_file(key)`.
  - On ready, `job["whole"]` holds the split paragraphs, or `job["reason"]` holds why not.
- Produces: `RewriteQueue.get(key)` works for passage jobs. It adds `"whole": list[str]|None` and the timing fields from the progress fix. `left` for a passage job is `seconds_per_paragraph * len(paras)` minus time in hand.
- Produces: in `/passage-rewrites`, `"whole": {"state", "reason", "offer": {"paragraphs": [...changed only], "score", "reaches", "toward", "target"}|null, "ahead", "running_for", "left"}|null`.
  - The offer is graded against the passage as it is now with the same target rule.
  - It is offered only if the raw gain is >= `MIN_RAW_GAIN`.
  - Paragraphs returned unchanged are left out.
  - If any changed paragraph fails `vet`, there is no offer and the reason says why.
- Copy (from the spec): wrong count gives `"The rewrite came back as {m} paragraphs instead of {n}, so it can't be placed; try again."`. A vet failure gives `"No usable rewrite of the passage (paragraph {k} {why}); try again."`.

- [ ] **Step 1: Write the failing tests.**
  - `test_whole_prompt_asks_for_the_same_number_of_paragraphs`.
  - `test_split_paragraphs_refuses_a_different_count`: 3 asked, 2 returned gives None.
  - `test_a_passage_job_writes_once_and_is_cached`.
  - `test_a_whole_passage_draft_with_a_dropped_number_is_set_aside_with_its_paragraph`.
  - `test_the_whole_passage_offer_leaves_out_unchanged_paragraphs`.
  - API: `test_rewrite_passage_then_replace_set_with_source_whole`.
- [ ] **Step 2: Run** them. Expected: FAIL, ImportError / 404.
- [ ] **Step 3: Implement.** `_do` branches on `job.get("kind")`. Passage jobs record time per paragraph (`elapsed / n`) into the same average.
- [ ] **Step 4: Run** both test files. Expected: PASS.
- [ ] **Step 5: Commit** ("Add-in service: rewrite a whole passage in one go, placed only when it keeps its paragraphs")

---

### Task 7: Create rewrites for all (queue and service)

**Files:**
- Modify: `src/provenance/addin/rewrite.py` (run state on `RewriteQueue`)
- Modify: `src/provenance/addin/api.py` (`GET /all-status`, `POST /create-all`, `POST /stop-all`; withdrawal on scan; Claude refusal)
- Test: `tests/test_addin_rewrite.py`, `tests/test_addin_api.py`

**Interfaces:**
- Produces, on `RewriteQueue`:
  - `start_run(hashes: list[str], doc: str) -> int`. It marks the jobs `run=True` and sets on_request jobs that have no drafts to pending. It does not set priority, so author requests still go first. It returns the count to write.
  - `stop_run() -> None`. Pending run jobs that were not asked for go back to `on_request`; the job in hand finishes.
  - `withdraw_missing(present: set[str], doc: str) -> int`. For pending run jobs of that doc whose hash is not in `present`: set them to `on_request` and drop their `run` mark.
  - `run_status() -> dict` returns `{"state": "idle"|"running"|"done"|"paused"|"stopped", "done": int, "total": int, "doc": str, "reason": str}`.
  - Hooks, set by the service and replaced in tests:
    - `keep_awake: Callable[[bool], None]` is called only from the worker thread: `True` when it takes a run job, `False` when the run ends, pauses or stops.
    - `on_run_end: Callable[[str, int, int, str], None]` takes `(state, done, total, doc)`. It is called once, from the worker, with `"done"` or `"paused"`. It is never called for a stop or for single requests.
  - Pause rule: a run job ending `unavailable` because of `OllamaError` or `OSError` pauses the run. Every other pending run job goes back to `on_request`; `reason` is the job's plain reason. A generic exception does not pause.
  - `set_rewriter(..., on_request_only=True)` during a run gives `state="stopped"`, `reason="Rewriting switched to Claude, so the run stopped."`.
- Produces, on `Api`:
  - `GET /all-status?scan_id`: `{"to_write": n, "seconds_per_paragraph", "run": run_status(), "offered": bool}`.
    - `to_write` counts every paragraph of every passage of the scan that is not replaced and whose job has no drafts, and that has no cache file for the current rewriter.
    - `offered` is false under Claude, or when `to_write == 0`.
  - `POST /create-all {scan_id}`: 400 `"Create rewrites for all works only with the rewriter on this PC."` under Claude. Otherwise `start_run(...)` with the scan's `doc_path`, and returns `run_status()`.
  - `POST /stop-all`: `stop_run()`, and returns `run_status()`.
  - In `scan`, after `enqueue`: `queue.withdraw_missing(set of this scan's hashes, doc_path)`.
  - In `/rescan-passage`, before `enqueue`: waiting run jobs for the paragraphs whose text changed are withdrawn the same way.

- [ ] **Step 1: Write the failing tests.** Use a fake clock and fake hooks.
  - `test_a_run_queues_every_unwritten_paragraph_behind_author_requests`
  - `test_stop_returns_waiting_paragraphs_and_finishes_the_one_in_hand`
  - `test_a_dead_rewriter_pauses_the_run_once_and_lets_the_pc_sleep`: the factory raises `OllamaError`, so `on_run_end` is called once with `"paused"`, `keep_awake` is called with True then False, and the rest are on_request.
  - `test_a_finished_run_calls_the_end_hook_once_and_single_requests_never_do`
  - `test_switching_to_claude_stops_the_run_without_the_end_hook`
  - `test_a_rescan_withdraws_waiting_paragraphs_that_are_gone`
  - API: `test_create_all_is_refused_under_claude` and `test_all_status_counts_only_paragraphs_with_nothing_on_disk`.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** both files. Expected: PASS.
- [ ] **Step 5: Commit** ("Add-in service: create rewrites for all, with Stop, a pause when the rewriter stops, and a hook at the end")

---

### Task 8: Keep-awake and the Windows notification

**Files:**
- Create: `src/provenance/addin/notify.py`
- Modify: `src/provenance/cli.py` (`serve`: wire the hooks; release keep-awake on exit)
- Test: `tests/test_addin_notify.py`

**Interfaces:**
- Produces: `keep_awake(on: bool, call=None) -> None`.
  - It calls `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` when `on`, and `ES_CONTINUOUS` alone when not.
  - `call` defaults to `ctypes.windll.kernel32.SetThreadExecutionState`, and to a no-op off Windows. It never raises.
- Produces: `notify(title: str, text: str, run=None) -> bool`. It shows a toast through `powershell -NoProfile -Command` using `Windows.UI.Notifications`, with the PowerShell AppID.
  - The text is passed through an environment variable, never interpolated into the command.
  - `run` defaults to `subprocess.run`. It returns False on any failure and never raises.
- Produces: `run_end_message(state: str, done: int, total: int, doc: str, reason: str) -> tuple[str, str]`.
  - `"done"` gives `("Provenance", f"Rewrites are ready for {name} ({total} paragraphs). Reopen it and press Scan.")`.
  - `"paused"` gives `("Provenance", f"Rewriting stopped after {done} of {total} paragraphs: {reason}")`.
  - `name` is the document's file name from `doc` (a path or URL).

- [ ] **Step 1: Write the failing tests.**
  - `keep_awake` passes the right flags to a fake `call`.
  - `notify` passes title and text in `env`, not in the command, and returns False when `run` raises.
  - `run_end_message` produces both messages, and the file name comes from a `file:///` URL and from a Windows path.
- [ ] **Step 2: Run.** Expected: FAIL, ModuleNotFoundError.
- [ ] **Step 3: Implement.** In `serve`:
  - set `queue.keep_awake = keep_awake`;
  - set `queue.on_run_end = lambda s, d, t, doc: notify(*run_end_message(s, d, t, doc, queue.run_status()["reason"]))`;
  - call `keep_awake(False)` in a `finally` around `serve_forever`.
- [ ] **Step 4: Run** `tests/test_addin_notify.py`. Expected: PASS. Then run one real toast by hand on this PC: `uv run python -c "from provenance.addin.notify import notify; print(notify('Provenance', 'Test notification'))"`. Expected: True, and a toast appears.
- [ ] **Step 5: Commit** ("Add-in service: keep the PC awake during a run and tell the author when it ends")

---

### Task 9: Pane copy and models (logic.mjs)

**Files:**
- Modify: `src/provenance/addin/static/logic.mjs`
- Test: `tests/js/logic.test.mjs`

**Interfaces:**
- Consumes: the `/passage-rewrites`, `/all-status` and `/suggestion-states` shapes (Tasks 5 to 7).
- Produces:
  - `offerLine(offer, n) -> string`:
    - `"Replace 3 of 6 paragraphs → under the line"` when `reaches` is "line";
    - `"Replace 3 of 6 paragraphs → Clear"` when it is "clear";
    - `"Replace 6 of 6 paragraphs → 58% of the way to clear"` when it is null.
  - `offerDetail(offer, before) -> string`: `"¶2, ¶4, ¶5 · 0.67 → 0.41"`. The ¶ numbers are `pos + 1`.
  - `passageAsk(pr) -> {label, note}`:
    - on this PC: `"Suggest rewrites for this passage"` / `"6 paragraphs · about 16 min on this PC"`;
    - when some paragraphs are already written: `"Write the other 3 paragraphs too"` / `"about 8 min on this PC"`;
    - under Claude: `"Ask Claude to rewrite these 6 paragraphs"` / `"Sends these 6 paragraphs to Anthropic; they leave this PC."`.
  - `wholeAsk(pr, n) -> {label, note, primary}`: `"Rewrite the whole passage in one go"`, with note `"about 16 min on this PC"` or the Claude note. `primary` is true when every paragraph is written and `combo` is null.
  - `noComboText() -> string`: `"Even together, the drafts for these paragraphs do not lower the passage enough. Rewriting the whole passage in one go may."`
  - `createAllLabel(n, per) -> string`, per Global Constraints. `aboutText` is exported for it.
  - `runLine(run, per) -> {head, detail, action: "stop"|"resume"|null}`. Running: the head is `"Creating rewrites for all – {done} of {total} paragraphs"`. Paused: the head is `"Rewriting stopped after {done} of {total} paragraphs"`, the detail is the reason, and the action is resume. Stopped: the detail is the reason (or "You stopped it."), and the action is resume.
  - `noRewriteText(passage, refused, hasSection)`: when `hasSection` and `n > 1`, it ends `"…so changing it alone moves the score little. See Rewrites for this passage above."`.
  - `badgeFor(passage, states, dismissed, sendsText, passageStates = {})`: `"Rewrite for the passage ready"` (kind `ready`) when `passageStates[passage.id] === "ready"`, ranked after "N rewrites ready" and before Writing/queued/none.
  - `readyToReplace(passage, states, dismissed, passageStates = {})` is also true for a passage-ready passage. `visiblePassages`, `navList` and `listOpts` callers pass `passageStates` through.

- [ ] **Step 1: Write the failing tests.** One test per function above, using the exact strings listed. Add a test that "Rewrite for the passage ready" counts under Ready to replace.
- [ ] **Step 2: Run** `node --test tests/js/*.test.mjs`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: all pass.
- [ ] **Step 5: Commit** ("Add-in pane logic: copy for passage rewrites and Create rewrites for all")

---

### Task 10: Pane wiring

**Files:**
- Modify: `src/provenance/addin/static/taskpane.js`, `taskpane.html`, `taskpane.css`
- Test: `tests/js/copy.test.mjs` (static copy present in the HTML); harness check (Task 11)

**Interfaces:**
- Consumes: everything in Task 9; the endpoints of Tasks 5 to 7.
- Produces (pane behaviour):
  - **Passage section.** In `renderPassage`, for a passage with at least 2 paragraphs, add a `<div class="section-label">Rewrites for this passage</div><div id="pr-card">` above "Rewrites for this paragraph".
    - It is filled from `S.passageRw.get(passage.id)`, which is fetched on open and polled every 5 s while anything in it is pending or running (the same pattern as `scheduleDetailPoll`).
    - Redraw only when `JSON.stringify` of its displayed fields changes. The waiting part uses `waitingProgress` with `{state, ahead, running_for, left, seconds_per_paragraph}` from the paragraph in hand. Show "{written} of {total} paragraphs written so far" while it is incomplete.
  - **Replace these N** (`replaceSet(source, btn)`):
    1. `/replace-set` (check).
    2. In one `Word.run`: locate each paragraph and check each with `replaceAllowed` and `countBlockers`. Abort before any swap if one fails, and name it ("Paragraph 4 changed since the scan…").
    3. Swap each, keeping the old texts. If a swap throws, put back the old texts of those already swapped, show `"Could not replace paragraph {k}; the passage is as it was."`, and do not call `/replace-set-done`.
    4. `/replace-set-done`, then update `S.byHash` for every new hash, `removeMarks` / `mark`, `renderAll`, `renderPassage`, and `viewMessage` with `replacedText(res)` and `nextStepButton`, then `settleFocus`. `S.busy` is held throughout.
  - **Compare** on a set shows each paragraph's `wordDiff` under its ¶ label.
  - **The passage now.** Single `replace()` sends `passage_now` (Task 1). `replaceSet` sends it too.
  - **List header.** Under the scan summary, when `/all-status` `offered`: `<button id="create-all">` with `createAllLabel`. Clicking shows an inline confirm (the spec's copy) with [Start] [Cancel]; Start posts `/create-all`.
    - While a run exists, `runLine` replaces the button, with Stop or Resume (Resume re-posts `/create-all`).
    - `/all-status` is polled with the existing 5 s `/progress` poll. `announce()` is called only when the head changes.
  - `/suggestion-states` `passages` is passed into `badgeFor`, `readyToReplace` and `visiblePassages`.

- [ ] **Step 1: Write the failing copy test.** `taskpane.html` contains the confirm copy's fixed sentence "You can close Word; keep the Provenance service window open."
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `node --test tests/js/*.test.mjs`. Expected: PASS.
- [ ] **Step 5: Commit** ("Add-in pane: rewrites for this passage, several-paragraph replace, and Create rewrites for all")

---

### Task 11: Harness check, full suites, hand-over

**Files:**
- Modify (scratchpad only): `harness/serve.py` canned answers for the new endpoints
- Modify: the hand-over note in the shared notes folder

- [ ] **Step 1:** Add canned `/passage-rewrites` states (writing; combo reaching the line; Weak combo reaching Clear; no combo with whole primary; whole ready), `/all-status` states (offered; running; paused) and `/replace-set*` answers to the harness.
- [ ] **Step 2:** At 320 px, in light and dark, check each state. Check: Replace these N, plus the forced failure path (the stub throws on the second insert, and the first paragraph is restored); the Create rewrites for all confirm, then Stop and Resume; the list badge "Rewrite for the passage ready" and the Ready-to-replace count; Tab order through the passage section.
- [ ] **Step 3:** Full suites. `uv run pytest tests/ -v -rfE > <scratchpad>/pytest_final.txt 2>&1` in the background, then read the tail. Then `node --test tests/js/*.test.mjs`.
  Expected: no failures beyond the known `cryptography` environment gap, if it appears.
- [ ] **Step 4:** Update the hand-over note: commits, test results, and the in-Word checks the harness can't do:
  - a real toast;
  - the PC staying awake;
  - an overnight run, then reopen and Scan;
  - a neighbour edit, then Replace.
