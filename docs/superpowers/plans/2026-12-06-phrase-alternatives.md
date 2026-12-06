# Phrase alternatives Implementation Plan

> **For agentic workers:** executed inline (superpowers:executing-plans), ledger in `.superpowers/sdd/2026-12-06-word-addin/progress.md`.

**Goal:** offer graded replacements for each phrase hint: list alternatives (card and panel) and in-context sentence
rewrites (panel, logged).
**Spec:** `docs/superpowers/specs/2026-12-06-phrase-alternatives-design.md`

## Global constraints

- Nothing new leaves the PC unless the author opted in to Claude (the rewriter setting already enforces this).
- Never use Claude's verdicts to grade; grades come from sample counts and the detector's raw score.
- Sentence swaps are logged; list swaps are not.

### Task 1: alternatives list and grading (`src/provenance/addin/alternatives.py`, `data/alternatives.yaml`)

- `load_alternatives(path=None) -> dict[str, list[str]]` (keys lower-case).
- `grade_alternatives(alts, own_texts, ai_texts) -> dict[str, dict]`: alt -> {grade, own_per_10k, ai_per_10k}; grade in
  {"yours", "neutral", "rare", "ai"} by the spec's rules (literal count, word boundaries on word-character edges).
- `options_for(matched_text, key, alts, grades, n=3) -> list[dict]`: {text, grade, own_per_10k, ai_per_10k}, "ai" dropped,
  ordered yours (own rate desc), neutral, rare; case follows the original; computed options for `colon_lead_in` and
  `markdown_emphasis`.
- Tests: `tests/test_addin_alternatives.py`: grading thresholds; ordering; case; AI-heavy dropped; computed options;
  every lexicon phrase has at least three alternatives in the shipped file.

### Task 2: alternatives in the scan, on the card and in the panel

- `find_phrases` widens an em dash match to the spaces around it. Scan phrases carry `alternatives`.
- Panel: card `suggestions` = the alternatives' texts; phrase detail lists them with `alternativeLine` (logic.mjs) and a
  Use button that swaps the matched text in Word and drops the mark.
- Tests: API scan returns alternatives; `alternativeLine` wording (JS).

### Task 3: in-context suggestions in the service

- `POST /phrase-suggest {scan_id, word_index, hash, start, length}` -> `{job}`; `GET /phrase-suggest?job=` ->
  `{state, versions:[{text, paragraph, toward, score}], elapsed, reason}`. Worker thread; one rewriter call asking for
  three lines; drop versions holding marked phrasing or equal to the original; grade by raw score where the paragraph is
  in a flagged passage.
- `POST /phrase-replace {scan_id, job, index, current_text}` -> checks the paragraph is unchanged, updates any stored
  passage holding it (score, progress), logs `led["edits"]` {event replaced, unit sentence, words, rewriter, hashes}.
- Disclosure counts sentence swaps from `edits`.
- Tests in `tests/test_addin_api.py` and `tests/test_addin_ledger.py`.

### Task 4: in-context suggestions in the panel

- Phrase detail: "Suggest in context" button, waiting text with elapsed time, versions with `contextLabel` (logic.mjs)
  and Use (paragraph replace with the existing blocker checks).
- Tests: `contextLabel` wording (JS).
