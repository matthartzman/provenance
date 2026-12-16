# Provenance

A local tool that scans a long-form manuscript (DOCX) for passages that look AI-written. It writes a **copy** of the manuscript with Word comments on flagged passages. Each comment gives the passage's score, the reasons, and 2–3 ways to fix it.

Status: **Milestones 1 and 2 are done.** `check`, `inspect`, `roundtrip` and `scan` work. The other commands are stubs that name the milestone where they will be built.

- Design and implementation plan: <https://claude.ai/artifact/TPsxmSUaunj8f3A2kgNKv9> (see the "v1 build: manuscript" tab)
- Milestones: [docs/PLAN.md](docs/PLAN.md)

## Principles

- The original manuscript is never modified.
- Detection runs locally. Text leaves the PC only if you ask for a voice-matched draft (optional API key).
- Scores are evidence with reasons and a confidence band, never a verdict.
- No "humanize" or detector-evasion feature. Remediation is rewriting, disclosure, or self-review.

## Quick start (Windows, PowerShell 7)

Clone **outside** OneDrive. OneDrive can dehydrate or truncate files in synced folders.

```powershell
winget install --id Python.Python.3.12 -e
winget install --id astral-sh.uv -e
git clone https://github.com/matthartzman/provenance.git C:\work\provenance
Set-Location C:\work\provenance
uv sync
pwsh ./scripts/update-manifest.ps1   # record known-good hashes once after cloning
pwsh ./scripts/check-files.ps1       # run before every build
uv run pytest
```

Check a manuscript:

```powershell
Copy-Item "$env:OneDrive\Books\Manuscript.docx" C:\work\manuscripts\ -Force
uv run provenance check C:\work\manuscripts\Manuscript.docx --source "$env:OneDrive\Books\Manuscript.docx"
```

Verify the parser on your own manuscript (the file is read, never modified):

```powershell
uv run provenance inspect   C:\work\manuscripts\Manuscript.docx
uv run provenance roundtrip C:\work\manuscripts\Manuscript.docx --keep C:\work\manuscripts\roundtrip-test.docx
# then open roundtrip-test.docx in Word: it should open with no repair prompt and show 20 comments
$env:PROVENANCE_MANUSCRIPT = 'C:\work\manuscripts\Manuscript.docx'; uv run pytest   # includes the real-manuscript test
```

Scan the manuscript (milestone 2 reports raw signals; scores and thresholds arrive in milestone 3):

```powershell
uv sync --extra ml          # one-off: installs torch and transformers (large download)
uv run provenance scan .\manuscripts\Manuscript.docx
# the first run downloads the Qwen2.5-0.5B model (about 1 GB); add --no-model to skip the surprisal signal
```

The report is written to `reports\<name>.signals.json` and the console lists every section and every
skipped paragraph by reason. To overrule a decision: `--include-section "Sources"`, `--exclude-section "Chapter 12"`,
`--grid-min-words 10`.

**Tables.** Table cells of 20 words or more are scored with the prose. Shorter cells (not header rows, labels or URLs)
are joined into separate passages per section and listed under **Tables (untested)**: the calibration checks cover
prose only, so these show where to look, are not counted in the headline numbers and do not block `check-ready`.
Their comments start "Table (untested):". Turn this off with `--no-tables`.

Find your own older writing (runs on your PC, nothing is uploaded; point it at your synced OneDrive):

```powershell
uv run provenance inventory "$env:OneDrive" --before 2024-01-01
# add --skip "Family" to leave folders out, or --no-default-skips to also read keys/taxes/book-draft folders
```

Set up your calibration sources (the real file stays on your PC, git-ignored):

```powershell
Copy-Item docs\sources.starter.yaml calibration\sources.yaml
notepad calibration\sources.yaml
uv run provenance sources          # usable words per stratum and what is still missing
```

AI text from your local Ollama (nothing leaves your PC; run once per model for a mix of generators):

```powershell
uv run provenance generate-ai --list-models
uv run provenance generate-ai --model llama3.1 --count 40 --seed 0
uv run provenance generate-ai --model qwen2.5:7b --count 40 --seed 1
```

Calibrate (the trust gate), then scan with it:

```powershell
uv run provenance sources                       # everything counted, nothing missing?
uv run provenance calibrate --max-per-stratum 300   # a quick first run; features are cached, so reruns are fast
uv run provenance scan .\manuscripts\Manuscript.docx   # picks up calibration\model.json automatically
```

`calibrate` prints the false-flag rate on your own writing by source type, how much AI text it catches,
passage-level F1 and calibration error, and PASS/FAIL against each gate. Flags are evidence to weigh, never verdicts.

Other people's writing can be a text PDF (a report or textbook): list it in `calibration\other\manifest.csv`, optionally with a
`pages` column such as `20-300` to skip front and back matter. A scanned PDF (page images) has no text and needs OCR first.

## Second reader (optional, sends text to Anthropic)

The local detector alone decides what is flagged. With `--second-reader`, a Claude model also reads each *flagged*
passage and adds to its Word comment a line quoting the wording that reads as generic, plus a draft rewrite of the first paragraph.

```powershell
uv sync --extra api
$env:ANTHROPIC_API_KEY = "sk-ant-..."     # a Console API key; a Claude Pro subscription does not include one
uv run provenance scan .\manuscripts\Manuscript.docx --second-reader claude-sonnet-5-5
```

Only flagged passages are sent, never the rest of the manuscript. The tool says how many passages and words it will send and
asks first (`--yes` skips the question). If the key, package or network fails, it says so and the comments keep the built-in
fix options. Without the option nothing leaves your PC. `--suggest-rewrites <ollama model>` is the fully local alternative.

## Word add-in (review inside Word)

A panel in Word scans the open document with the same calibrated detector and underlines passages that resemble AI
text in three groups: **Strong** (above the strict cut-off), **Mild** (above your chosen setting) and **Weak** (worth a
look, not flagged). Each passage shows "N× more common in AI text than in your writing", worked out from the
calibration (recalibrate once to get the figure; older calibrations show the score only). Clicking an underline, or
moving the cursor into a marked paragraph, shows up to two rewrites in your style and one edit to make yourself;
In a flagged passage of several paragraphs, the scan rescores the passage with each paragraph left out: only
the paragraphs that drive the score are underlined and rewritten automatically (the others can be asked for).
Stock AI phrasing from `data/lexicon.yaml` is underlined in blue as a hint, only where your own pre-2022 writing
uses it less than once per 10,000 words and the AI samples use it at least twice as often; each mark says how much
more common it is in the AI samples.
**Replace** swaps a rewrite in and records it in the review log (save the document first). To write the disclosure
from that log, run `uv run provenance disclose <the .docx> --addin`; it names those passages.
Each phrase hint offers plainer options from `data/alternatives.yaml` (edit it to add your own words), on the Word
card and in the panel, graded by how often you and the AI samples use them; options twice as common in the AI samples
are never offered. These swaps are not logged. In the panel's list, rolling over a phrase shows its options. Patterns a rule can undo get rewrites of the marked words themselves ("not only X but also" becomes "X and"; "from X to Y" becomes "X and Y"; three adjectives become two). Each em dash keeps three options, with the punctuation its sentence needs first (commas round an aside, a colon before a short ending, a semicolon before a second clause), and **Fix all em dashes** applies that first option to every dash at once (Undo in Word reverses it). **Suggest in context** asks the rewriter for three versions of the
sentence, graded by how far each moves its passage toward the cut-off; a version you use is logged and disclosed.
**Keep: my own writing** and **Declare AI-assisted** record your answer for a passage in the same log, so the report
can be ready without rewriting everything; **Dismiss** only hides the underline.

```powershell
uv sync --extra addin --extra ml
uv run provenance addin-install        # once: Windows asks you to trust a local certificate (choose Yes)
uv run provenance serve                # leave this running while you use the panel
# restart Word, then Home > AI text review > Scan
```

- Runs on this PC. Rewrites come from a local Ollama model (`gemma4:latest` by default). Settings has one **Rewriter**
  list: the models installed in Ollama, each marked for speed and strength on this PC, then three Claude models.
  Choosing Claude asks you to confirm its caveats first: the text you ask to rewrite (and, if ticked, your style
  excerpts) is sent to Anthropic, and every request uses API tokens billed to your account. The add-in
  counts each request's tokens (model, time and token counts only, never text) in
  `%USERPROFILE%\.provenance\addin\claude_usage.jsonl`, and Settings shows the totals, so the cost can be estimated. The first time, it also asks for your Anthropic API
  key. The key is kept encrypted for your Windows account (`%USERPROFILE%\.provenance\addin\anthropic.key`, Windows
  data protection), and you are asked for it again only if Anthropic refuses it or you choose **Change key**. Claude
  is never switched on when the service starts.
- Style examples are short excerpts of your own writing dated before 2022, taken from `calibration/sources.yaml`.
- A rewrite is offered only if it lowers its passage's score; it says whether it clears the flag. **Lower on this
  detector only**: other detectors may still flag it.
- Scores are per passage of about 300 words, not per sentence. Replace is turned off for paragraphs with footnotes,
  comments, fields or citations, links, content controls or tracked changes (it would delete them).
- The underlines are not saved in your file. Windows Word desktop (Microsoft 365) only. `addin-uninstall` removes it.
- The add-in's certificate, settings, cache and review logs live in `%USERPROFILE%\.provenance\addin`.

## Check a web page (Markdown) before posting it

Word opens a `.md` file as plain text and does not run the add-in on it, so Markdown pages are checked in your browser
instead: your page on the left, the same panel on the right.

```powershell
uv run provenance check-install        # once, in the folder that holds calibration/: puts an icon on your desktop
```

Double-click **Provenance check** and choose a page (or drag a file onto the icon). It starts the service if it is not
already running, in a minimised window; closing that window stops it.

- **Checked:** only what is posted. The body's paragraphs and list items, and the sentences in the settings block or a
  `.yaml` file that appear on the site. Headings are shown but not scored; quotations, code, tables, HTML, sources lists
  and short or hidden settings (title for search engines, description and the like) are left out.
- A page needs about 150 words of text to be scored; a shorter one says so rather than reading as clear.
- **Replace saves to the file at once.** Only the changed words change: links, bold and italics, line endings and the
  rest of the file stay as they were. A rewrite that would lose a link or formatting is not offered, and a paragraph
  holding inline HTML, an image or a footnote is left for you to edit.
- **Undo last change** puts the file back exactly as it was before that click. A copy of each file as first opened is
  kept in `%USERPROFILE%\.provenance\addin\backups`. Edits you make in your editor are never written over.
- Keep, Declare AI-assisted and Replace are logged as in Word: `uv run provenance disclose <the file> --addin`.
- `.md`, `.markdown`, `.yaml` and `.yml`. `uv run provenance check-uninstall` removes the icon.

## Commands

| Command | Purpose | Milestone |
| --- | --- | --- |
| `check` | Integrity check: truncation, corruption, cloud-only placeholder | 1 (done) |
| `inspect` | Show what the parser sees: paragraphs, words, tables, headings, styles | 1 (done) |
| `roundtrip` | Prove that annotating changes nothing but comments and highlights | 1 (done) |
| `extract-sent` | Copy only your sent mail out of a big Takeout export, once, so the big file can be deleted | 3 (done) |
| `import-mail` | Check your sent mail from a Google Takeout MBOX: what is used, what is skipped (local only). The first read of an export indexes where your messages sit (positions only, no text, in `~/.provenance/mail-index`); later runs skip that slow pass | 3 (done) |
| `sources` | Read every calibration source and report usable words per stratum and what is missing | 3 (done) |
| `generate-ai` | Make AI-written calibration text from generic topic prompts, with a local Ollama model (`--model`, no key) or the Anthropic API (`--backend anthropic`: uses the saved key, costs API tokens, counted in the usage log) | 3 (done) |
| `api-key` | Save your Anthropic API key once, typed hidden, encrypted for your Windows account; shared with the add-in (`--status`, `--forget`) | |
| `inventory` | List every Word file in a folder (dates, words, authors, prose hints) to choose your own writing; runs locally | 3 (done) |
| `import-other` | Check other people's pre-2022 writing for calibration (stratum E) | 3 (done) |
| `import-linkedin` | Build the voice profile from your LinkedIn export (own posts only) | 3 |
| `calibrate` | Fit calibrated scores on your writing, set the 1% threshold, test the milestone gates | 3 (done) |
| `recalibrate` | Build a candidate calibration and install it only if it keeps every passing check, catches no source of AI text more than 5 points less, and is better; the old one is kept as a dated backup; each run logged (numbers only) in `reports/calibration_log.csv` | ongoing |
| `scan` | Score every window; with a calibration, also write a commented copy, a ledger and an HTML report (`--sensitivity strict\|balanced\|sensitive`, optional `--second-reader`) | 2, 4 (done) |
| `rescan` | Re-score only the paragraphs you edited and read your KEEP / AI-ASSISTED replies; updates the ledger and HTML report | 4 (done) |
| `disclose` | Write the disclosure statement and integrity report (Markdown) from your KEEP / AI-ASSISTED replies | 5 (done) |
| `check-ready` | Fail while any flag is unresolved or any edited flagged passage has not been re-scored | 5 (done) |
| `addin-install` / `addin-uninstall` | Set up (or remove) the Word add-in: local certificate and add-in entry | add-in |
| `serve` | Run the local service the Word add-in talks to (`--no-detector` serves the panel files only) | add-in |
| `check-install` / `check-uninstall` | Put (or remove) the **Provenance check** desktop icon, for Markdown web pages | add-in |

## Layout

```
scripts/   PowerShell integrity checks (check-files.ps1, update-manifest.ps1)
src/       provenance package
tests/     pytest suite (includes truncated-DOCX fixtures)
data/      lexicon of AI-phrasing markers
docs/      plan and milestones
```

`calibration/`, `manuscripts/` and `manifest.sha256` are git-ignored: your writing never enters the repository.
