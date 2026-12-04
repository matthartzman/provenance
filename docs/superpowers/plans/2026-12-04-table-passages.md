# Table Passages Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Score short grid-table cells as separate, untested passages without changing any prose result.

**Architecture:** `segment` builds a second list of windows from the cells it would otherwise skip as too short.
`run_scan` scores them into `ScanReport.tables`. `remediate` turns flagged ones into `T-nnn` flags kept in
`ledger["table_flags"]`; `cli scan` reports them apart from the prose.

**Tech Stack:** Python 3.12, python-docx, typer, pytest.

**Spec:** `docs/superpowers/specs/2026-12-04-table-passages-design.md`

## Global Constraints

- Prose windows, scores, flags, `excluded` counts and headline counts are identical with tables on or off.
- Table results are always labelled "untested"; a flagged one's comment starts `Table (untested):`.
- `scan` has tables on by default; `--no-tables` turns them off. The library default is off.
- Old ledgers (no `table_flags`) still work with `rescan`, `check-ready` and `disclose`.
- Nothing is sent anywhere; `--second-reader` and `--suggest-rewrites` do not touch table passages.
- No commits unless the author asks.

## Review Focus

1. A section that is only tables: it still gets a table passage.
2. A one-row table: its row is content, not a header.
3. Table text under 150 words in a section: reported as too short, never scored.
4. A manuscript without tables: no table section, no error.
5. A ledger written before this change: rescan and disclose still work.

---

### Task 1: Table windows in the segmenter

**Files:** Modify `src/provenance/segment.py`; create `tests/test_tables.py`.

**Interfaces (produces):** `SegmentConfig.table_passages: bool = False`; `Segmentation.table_windows: list[Window]`,
ids continuing after the prose window ids.

- [ ] Tests: prose `windows` and `excluded` equal with the option on and off; table windows hold only short cells
  from rows after the first, none of them URL-only-plus-two-words; a one-row table keeps its row; a table-only
  section gets a window; under 150 words gives `insufficient=True`; no tables gives `[]`.
- [ ] Run, expect failure. Implement: eligible blocks are those skipped as `grid-cell-short`, not in the first row of a
  table with 2+ rows, with more than `label_max_words` words once `(?:https?://|www\.)\S+` is removed. Pool per
  section with the prose window sizes.
- [ ] Run, expect pass.

### Task 2: Scoring

**Files:** Modify `src/provenance/scan.py`; test `tests/test_tables.py`.

**Interfaces (produces):** `ScanReport.tables: list[dict]` (same row shape as `windows`);
`report.meta["tables"] = {windows, windows_scored, words_scored, windows_flagged, words_flagged}` when enabled.

- [ ] Test: `report.windows`, `report.meta["calibration"]` and `meta["words_scored"]` equal with tables on and off;
  `report.tables` rows carry `score`.
- [ ] Implement: score both lists; edit-trail totals come from prose windows only; smoothing groups by (table, section).
- [ ] Run, expect pass.

### Task 3: Flags, ledger, rescan, disclosure, HTML

**Files:** Modify `src/provenance/remediate.py`; test `tests/test_tables.py`.

**Interfaces (produces):** `build_flags(report, parsed, sensitivity, lexicon=None, table=False)` -> ids `T-001`, `flag["table"] = True`;
`build_uncertain(report, parsed, table=False)` -> ids `TU-001`;
`new_ledger(report, flags, sensitivity, uncertain=None, table_flags=None, table_uncertain=None)`.

- [ ] Tests: comment starts `Table (untested): Provenance T-001`; a reply `AI-ASSISTED` on it gives status `disclosed`
  after `rescan_ledger` and `T-001` in `disclosure_markdown`; an unanswered table flag is not in `unresolved`; the HTML
  has `Tables (untested)`; a ledger with the table keys removed still rescans, discloses and renders.
- [ ] Implement. `_OWN_ID` accepts the table prefix and `T-` ids; `rescan_ledger` walks both flag lists.
- [ ] Run, expect pass.

### Task 4: Command line and README

**Files:** Modify `src/provenance/cli.py`, `README.md`; test `tests/test_tables.py`.

- [ ] Test (CLI with the stub model): default scan prints a `Tables (untested)` line and writes `T-` comments;
  `--no-tables` writes none.
- [ ] Implement `--tables/--no-tables` (default on), console line, both flag lists into the ledger and commented copy,
  `rescan` and `check-ready` notes for table flags.
- [ ] Run the whole test suite.

### Task 5: Rescan a real manuscript

- [ ] `uv run provenance scan <manuscript> --sensitivity balanced --out reports\<new folder>`; compare the prose flags
  with the previous balanced scan (must match) and report the table results.
