# Score table text as separate, untested passages

Size: a small change. Approved in conversation on 2026-12-04.

## Intent

A grid-table cell is only scored if it has 20 or more words, so in a table-heavy manuscript thousands of words
are never looked at. The goal is a pointer to the table text worth checking, without changing anything about
the prose results.

## Goals, non-goals, anti-goals

- Goal: score short grid-table cells and show which passages resemble AI text.
- Non-goal: calibrate the detector on table text (a later step, only if this turns up flags worth chasing).
- Anti-goal: presenting table scores as tested. The calibration gates say nothing about table text.
- Anti-goal: any change to prose windows, scores, flags or headline counts.

## Approaches

| Approach | Trade-off |
| --- | --- |
| **A. Separate table passages (chosen)** | Prose results unchanged. Table scores are only a pointer. |
| B. Mix short cells into the prose windows | Simplest, but changes prose scores and hides which flags come from tables. |
| C. Calibrate on table text | The only way to trust table scores, but needs table data the author may not have and a long calibration run. |

A was picked because it answers "where should I look?" quickly and cannot weaken the existing results.

## Design (as approved)

- **Which tables:** grid tables only. Single-cell callout boxes are already scored as prose.
- **Left out:** header rows, one- or two-word labels, URLs. Skipped sections (index, sources, and so on) stay skipped.
- **Grouping:** each cell paragraph counts as a paragraph, in row order. A section's table text is pooled into
  passages of about 300 words (the calibration's window size), kept apart from the prose. A section with less
  table text gets one passage if it has at least 150 words; below that it is reported as too short to score.
- **Scoring:** the same model and cutoff. Smoothing runs over table passages on their own.
- **Reporting:** a separate "Tables (untested)" list in the report and ledger. Not counted in headline numbers.
- **Reviewed copy:** a flagged table passage gets a comment starting "Table (untested):", with all its cells highlighted.
- **Switch:** on by default in `scan`; `--no-tables` turns it off.
- **Then:** rescan a real manuscript and report.

## Calls made while writing this up (correct any of them)

1. A table passage holds only the cells the prose scan skips as too short (3 to 19 words by default). Cells of
   20 words or more stay in the prose, so no paragraph is scored twice.
2. "Header row" means the first row of a grid table that has two or more rows.
3. A cell paragraph with two words or fewer once URLs are removed is left out.
4. Replies on table comments are honoured: `rescan` re-scores edited table passages, and `disclose` lists the
   ones you mark AI-ASSISTED or KEEP. Unanswered table flags do not block `check-ready`, because the flag is
   untested. An edited table passage that has not been re-scored does block it, like any other.
5. `--second-reader` and `--suggest-rewrites` do not apply to table passages.

## Left to the builder

Names of fields and helpers, the wording of report notes, and test fixtures.
