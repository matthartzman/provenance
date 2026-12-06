# Handover: continue `provenance` in a local session

Read this first, then `README.md` and `docs/PLAN.md`. Repo: matthartzman/provenance, branch main, latest commit `2a64db1`. 158 tests pass, 3 skipped.

## What this is
A local Windows CLI that scans a DOCX manuscript for AI-written passages, calibrated on the author's own writing. Flags are evidence to weigh, never verdicts. The manuscript is never modified; the tool writes a copy. Runs with no API key.

## How to work with the user (standing preferences)
- The user runs on Windows in PowerShell. Give PowerShell commands, not Bash. Repo is at `C:\Projects\Provenance`.
- Ask clarifying questions only if really needed. Keep tokens low in agents and loops. Delegate only when it adds speed or quality.
- OneDrive can truncate files: check files for truncation before building.
- No model identifiers in commits or PRs. Commits end with the attribution lines the session gives.
- Anything sent to an outside service leaves the PC: make it opt-in with a clear notice.

## Current state (all committed and pushed)
- Detector: language-model surprisal (default scorer `Qwen/Qwen2.5-0.5B`), lexicon (`data/lexicon.yaml` v2) and style features, logistic regression, isotonic calibration, HMM smoothing. Windows are 150 words by default; the current calibration uses 300 (`CalibratedModel.window_words`; scan reads it). Sections of at least half a window are scored as one short window.
- Modes (own-writing false-flag budget): `strict` 1%, `balanced` 3% (default), `sensitive` 5%. Set by `MODES` in `calibrate.py`.
- Five gates: own-writing false flags <=1% at strict; unedited recall >=85% and light-edit recall >=60%, both at balanced; passage F1 >=0.80; ECE <=0.05. Long-form human prose false flags are informational only.
- Word cycle (milestones 4 and 5): `scan` writes `reports/<stem>.reviewed.docx` (Word comments, flagged text highlighted), `.ledger.json`, `.report.html`; `rescan` re-scores edited passages and reads KEEP / AI-ASSISTED replies; `check-ready` fails while flags are unresolved; `disclose` writes the disclosure Markdown. Validated end to end on an AI control chapter (7 of 8 windows flagged; the human manuscript had 0 of 17).
- Comments always show a Why line, a Measured line and 3 to 4 fix options (`remediate.py`: `comment_text`, `fix_options`).
- Optional rewrites: `scan --suggest-rewrites <ollama model>` (local) and `scan --second-reader <claude model>` (sends only flagged passages to Anthropic after a confirmation; needs `ANTHROPIC_API_KEY` and `uv sync --extra api`; documented in the README). The second reader has not been tried against the real API and is not validated.
- Word add-in (branch `word-addin`; spec `docs/superpowers/specs/2026-12-06-word-addin-design.md`, plan `docs/superpowers/plans/2026-12-06-word-addin.md`): `src/provenance/addin/` (`core.py` scan and groups, `rewrite.py` style rewrites and queue, `ledger.py`, `api.py`, `server.py`, `install.py`, `static/` task pane). Commands `addin-install`, `serve`. Runtime files in `~/.provenance/addin` (certificate, manifest, settings, rewrite cache, one ledger per document). Calibrations now store `ai_ratio` (score -> how much more common in AI text); the current `calibration/model.json` predates it, so the panel shows scores only until the next recalibration. JS helpers are tested with `node --test tests/js/logic.test.mjs`.
- Calibration data (local, not in git): `calibration/` with the user's own writing, other-people's writing (stratum E), and about 30 AI generators' text (claude, gemini, perplexity, gemma, phi4, llama, mistral, qwen and others) listed in `calibration/ai/manifest.csv`. Tools: `generate-ai`, `split-ai`, `sources`, `inventory`.

## Do this first
1. Recalibrate at 300-word windows, and read the result against the gates:
   ```powershell
   cd C:\Projects\Provenance
   git pull
   uv sync --extra ml
   uv run provenance calibrate --max-per-stratum 300 --window-words 300
   ```
   Do not interrupt it: scored windows are cached every 25 windows, so a rerun resumes. Expected: all five gates PASS and no "indicative only" warning. This is not yet verified.
2. If all five pass: issue #3 (calibration gates) can be closed. If one fails, say which gate, then adjust thresholds or data; do not loosen a gate to pass.
3. Re-scan the control and read the restored comment detail (commit `8bf330f`, not yet confirmed by the user):
   ```powershell
   uv run provenance scan "manuscripts\ai-control.docx" --sensitivity balanced
   ```
4. Then, on a real manuscript with sections and tables: `scan`, edit/reply in Word, `rescan`, `check-ready` (expect READY), `disclose`.

## Open ideas (only on the user's say-so)
- Validate the second reader: run it on windows of known authorship (known AI, the user's own) and check that its remarks separate them. Needs an API key and about 100 short calls.
- More Claude-written calibration samples (`generate-ai --backend anthropic`); expected gain is small, since about 62 Claude files already exist.
- Deep mode (two-model Binoculars signal) was deliberately not built: little demonstrated gain.
- Do not use Claude's own verdicts as a detector or a calibration signal (uncalibrated, biased on polished prose, sends text out).

## Gotchas learned
- Word re-IDs paragraphs on save; flags are located by their comment (author "Provenance", text starting "Provenance P-00N:"), then by section heading plus offset. A replaced paragraph loses its comment, so the heading fallback applies.
- Word gives pasted prose the heading's style; `MAX_HEADING_WORDS = 30` handles that.
- Isotonic probabilities are a step function: a window exactly at the threshold is not flagged.
- `.gitignore` excludes `*.docx`; calibration data and reports stay local.
- Use `uv`, not bare `python`. Relative paths in PowerShell/.NET can resolve against `C:\WINDOWS\system32`, so use absolute paths.
- Reading and writing the same file in one PowerShell pipeline locks it; read into a variable first.
- A cloud session cannot reach the user's PC. The user's Remote Control list shows `provenance` as not available to cloud sessions, so local work needs a local session.
