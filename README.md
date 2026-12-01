# Provenance

A local tool that scans a long-form manuscript (DOCX) for passages that look AI-written. It writes a **copy** of the manuscript with Word comments on flagged passages. Each comment gives the passage's score, the reasons, and 2–3 ways to fix it.

Status: **Milestone 1 (Foundations) in progress.** `provenance check` works. The other commands are stubs that name the milestone where they will be built.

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

## Commands

| Command | Purpose | Milestone |
| --- | --- | --- |
| `check` | Integrity check: truncation, corruption, cloud-only placeholder | 1 (done) |
| `import-mail` | Build the voice profile from sent email (local only) | 3 |
| `import-linkedin` | Build the voice profile from your LinkedIn export (own posts only) | 3 |
| `calibrate` | Fit thresholds on your own writing | 3 |
| `scan` | Score the manuscript and write `*.reviewed.docx` | 2–4 |
| `rescan` | Re-score edited paragraphs and read comment replies | 4 |
| `disclose` | Write the disclosure statement and integrity report | 5 |
| `check-ready` | Fail while any flag is unresolved | 5 |

## Layout

```
scripts/   PowerShell integrity checks (check-files.ps1, update-manifest.ps1)
src/       provenance package
tests/     pytest suite (includes truncated-DOCX fixtures)
data/      lexicon of AI-phrasing markers
docs/      plan and milestones
```

`calibration/`, `manuscripts/` and `manifest.sha256` are git-ignored: your writing never enters the repository.
