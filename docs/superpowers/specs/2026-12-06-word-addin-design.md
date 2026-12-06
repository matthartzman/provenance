# Word add-in: review panel, underlines and swap-in suggestions

Status: approved 2026-12-06. Date: 2026-12-06.

## Intent

Today `provenance scan` writes a reviewed *copy* of a manuscript (yellow highlights and Word
comments) plus an HTML report. The author wants the findings **inside Word, on the document they
are writing**, in the style of the Grammarly panel:

1. a panel on the right that scans or rescans the open document, shows probability scores and
   groups what it found;
2. a visible mark on each passage that may be AI-written;
3. clicking a mark shows one to three options; choosing one and pressing **Replace** puts that
   text into the document at once, with no further step.

A suggestion has two jobs, and both count: the passage should stop being flagged, and it should
sound like the author.

## Goals

- Scan the open document from the panel with the existing pipeline and calibration (no second
  detector, no new scoring rules), and show each passage's calibrated score.
- Mark every flagged paragraph in the document with a coloured underline that is not saved into
  the file.
- Per flagged paragraph: up to two rewrites written in the author's style and checked by the
  detector, plus one edit for the author to make themselves.
- Replace writes the chosen option verbatim into the paragraph, keeping its formatting.
- Nothing covers the text being reviewed: the panel can be undocked and dragged anywhere (Word
  remembers where), and the small card by the text closes on click-away.
- Every Replace is recorded in the review ledger and counted in the disclosure.
- Everything runs on the PC by default.

## Non-goals

- Word on the web, Mac, or other editors. Windows Word desktop (Microsoft 365) only.
- Real-time scoring while typing. Scoring happens on Scan/Rescan and after a Replace.
- Replacing the CLI, the reviewed copy or the HTML report.
- Publishing the add-in to the Office store.
- Margin bars (considered; rejected because they would change and be saved in the file).

## Anti-goals (would be a failure even if it works)

- Text leaving the PC without the author switching it on (the opt-in Claude rewriter is the only
  path out, and it shows a notice each session).
- Presenting a swapped-in rewrite as "human" or "verified". It only scored lower on *this*
  detector; other detectors may still flag it, and the panel says so.
- Changing anything in the document other than the text the author chose to replace.
- Using Claude's verdicts as a detector or calibration signal (standing project rule).

## Constraints

- **Marks are Word annotations** (Office.js `insertAnnotations` with critique annotations,
  WordApi 1.7; this PC runs Microsoft 365 16.0.20625). They show as coloured underlines, are not
  written into the document, and carry a built-in popup with a title, subtitle and suggestion
  list, with click and accept events. The first spike confirms: the requirement set is available
  on this build; annotations are not saved, printed or shared with the file; how many suggestions
  and how much text the popup holds.
- **Word requires HTTPS** for the add-in page, also on localhost. Setup creates a local
  certificate and asks the user to trust it once (one Windows prompt); the add-in is installed by
  sideloading a manifest. Both in `provenance addin install`, with plain instructions.
- **The detector is Python** (Qwen2.5-0.5B surprisal + calibration). The add-in talks to a local
  service on `https://localhost:<port>` that wraps the existing code, bound to localhost only.
- **Scores are per passage.** The current calibration scores ~300-word windows
  (`window_words` in calibration/model.json); a paragraph shows its passage's score.
- **Local rewrites come from Ollama** and take roughly 30–90 s per paragraph on this PC, so they
  are prepared in the background after a scan, not on click.
- **The repository is public:** no manuscript text, titles or the author's writing in code, tests
  or docs.

## Approaches considered

- **A. Office.js add-in + local Python service (chosen).**
- B. A separate review window that renders the document with true margin marks and writes
  accepted changes to a copy of the .docx. Not chosen: the author wants this where they write.
- C. VSTO/COM add-in in C#. Much heavier, and still no true margin marks without a screen
  overlay. Dropped.

Within A, marks: margin bars via paragraph borders (needs an OOXML round trip that rewrites each
paragraph, is saved with the file, can appear as tracked revisions and can disturb footnotes and
comments) vs **annotation underlines (chosen by the author)**. Suggestions: a separate dialog
window (reopens centred every time, cannot call Word) vs **the task pane (chosen by the author)**.

## Design

### Pieces

1. **Local service** (`provenance serve`, new package `src/provenance/addin/`): serves the
   add-in's static files and a JSON API; loads the scorer, lexicon and calibration once.
2. **Add-in**: manifest plus one task-pane page (plain HTML/JS, no build step required). Logic
   that does not touch Word (mapping, grouping, state) lives in plain functions testable outside
   Word.
3. **Install command** (`provenance addin install` / `uninstall`): writes the manifest, creates
   and trusts the localhost certificate, registers the sideload, prints what it did.

### Scan / Rescan

- The pane sends the open document (`getFileAsync`, compressed .docx; works unsaved) with the
  chosen sensitivity (strict / balanced / sensitive, default balanced).
- The service runs the existing `run_scan`, `build_flags` and `build_uncertain` and returns
  passages with their paragraphs' text, raw and smoothed scores, reasons and edit tips.
- The pane maps each flagged block to a Word paragraph by normalised text (existing `_norm`), in
  document order, and annotates it. Paragraphs it cannot match are listed as "could not mark"
  with an excerpt, never guessed.
- Rescan removes this add-in's annotations, then scans again.

### Groups and scores

Three groups (author's choice), each with a number in the spirit of Grammarly's "20× more
frequent in AI text":

- **Strong**: raw passage score above the calibration's *strict* cutoff (currently 0.900). Red.
- **Mild**: above the chosen sensitivity's cutoff (or joined by the smoother), below strict.
  Amber.
- **Weak**: the existing uncertain band, below the cutoff. Grey underline; the self-edit tip
  is shown at once, rewrites only when the author asks for them on that paragraph.
- **Tables (untested)**: listed separately, not marked, as the CLI treats table text.

**The number** shown on every passage, card and group header:
"**N× more common in AI text than in your writing**", where N = (share of AI passages scoring
at least this high) ÷ (share of the author's own passages scoring at least this high), with the
calibrated score beside it (e.g. "0.865"). Group headers show the range, as Grammarly does
(e.g. "Strong · over 50×", "Mild · 10–49×", "Weak · under 10×"; the real edges come from the
calibration).

- Computed at calibration time from the out-of-fold scores the calibration already produces
  (own writing = strata A, B and D; AI = all AI strata), stored in calibration/model.json as a
  small monotone table of score → N. This is a change to `calibrate.py`; it lands before the
  planned recalibration so the new model carries the table.
- Where fewer than 5 own passages score that high, N is computed as if 5 did and shown as
  "over N×", so a thin tail never produces an inflated or infinite figure.
- A calibration without the table (the current one) shows the score only, with "recalibrate to
  see how much more common in AI text".
- The gates warning still shows when the calibration has not passed all its gates.

### Panel

- Header: Scan / Rescan, sensitivity, last-scan time, gates warning.
- Counts per group; a list of passages (excerpt, score, group). Clicking one scrolls Word to it.
- **Detail area** for the current paragraph (the one clicked in the list, the annotation clicked,
  or where the cursor is): score and reasons in one line; up to two rewrites, each with the
  passage score it would give and a **Replace** button; one edit to make yourself; **Dismiss**.
- Moving the cursor only updates the detail area; nothing opens or takes focus on its own.
- Settings: rewriter model, Claude opt-in, which own-writing sources serve as style excerpts.
- Note under every rewrite: "Lower on this detector only."

### Annotation card (by the text)

- Title: group and "N× more common in AI text". Subtitle: the top reason. Suggestions: the rewrites that qualified
  (shortened if the popup limits length; the panel has the full text). Accepting one in the card
  does the same as Replace in the panel. If no rewrite is ready yet: "Preparing suggestions; see
  the panel."

### Rewrites in the author's style

- Prepared in the background for every Strong and Mild paragraph after a scan, Strong first,
  then in document order; the panel shows "suggestions ready: n of m". Selecting a paragraph not
  yet done moves it to the front of the queue.
- Prompt: the existing `suggest_rewrite` instructions plus three ~150-word excerpts of the
  author's own writing dated before 2022 (the pre-2022 mail sources in the sources file), never
  from the open document. Undated long documents only if ticked in Settings.
- Default local model `gemma4:latest` (fastest installed in the long-form runs); configurable.
  Two rewrites per paragraph at two temperatures.
- **Testing a rewrite:** put it into its passage with the other paragraphs unchanged and
  recompute the passage's raw score (no smoothing). Show it only if it lowers that score; label it
  "clears the flag" if the passage drops below the cutoff, otherwise "lowers the passage from X
  to Y". One paragraph of three rarely clears a passage alone, and the label says so.
- **Claude rewriter (opt-in)**: off by default; switching it on shows "The flagged paragraphs
  (and, if ticked, your style excerpts) will be sent to Anthropic." Needs ANTHROPIC_API_KEY;
  reuses `anthropic_completer`.
- Cached by paragraph text hash, so a rescan of unchanged text does not redo them.

### Replace

- Inserts the chosen rewrite as the paragraph's text immediately, keeping paragraph style and the
  first run's character formatting; then rescores the passage and updates or removes its
  annotation. The mark comes off when the passage's raw score is below the cutoff. A Rescan can
  bring a neighbouring flag back through smoothing; the panel notes flags that come only from
  smoothing.
- If Word's Track Changes is on, the replacement is tracked; the add-in never changes that
  setting. Replace aims for one undo step but may take more.
- **Disabled** for a paragraph holding a footnote or endnote reference, comment, field (including
  citations), hyperlink, content control or tracked revision: replacing its text would delete
  them. The panel says "edit this one by hand" and still shows the rewrites to copy from.

### Ledger and disclosure

- The service keeps a ledger per document in the existing format (`new_ledger`, `save_ledger`),
  stored next to the document's reports, keyed by the document's path.
- Every Replace adds an event to its flag: time, paragraph text hash before and after, the
  rewriter (local model name or Claude model), and the passage score before and after. The flag's
  status becomes "replaced with a suggested rewrite".
- `disclosure_markdown` counts replaced passages and names the rewriters used, so the disclosure
  states plainly that those passages contain machine-suggested text.
- Self-edits typed by the author are not logged as replacements; a later Rescan records them as
  edited, as today.

### Errors

- Service not running: the pane says how to start it (`provenance serve`) and retries on Scan.
- Ollama not running or model missing: the panel shows the self-edit tip only and says why.
- Annotations API unavailable on this Word: the add-in says so and falls back to the panel list
  with click-to-scroll (no marks in the text).
- Document changed since the scan: a paragraph whose text no longer matches loses its mark and its
  suggestions; Rescan restores consistency.

## Left to the builder

- HTTP framework (standard library vs a light dependency), port, cache location.
- How the certificate is generated and trusted (one prompt the user sees).
- JSON shapes between pane and service.
- Colours and panel styling (follow the screenshot's plain look).
- Test approach for Word-only parts (manual checklist) vs plain-function unit tests.
