# Check page for Markdown files — design

Date: 2026-12-08. Approved by the author 2026-12-08. Builds on `claude/passage-rewrites-6ca65e` (passage rewrites, one-passage rescan, Create rewrites for all).

## Why

The author writes content for their website as `.md` files and wants to check it before posting: find passages that read
like AI text, get suggested rewrites, and fix the file. The request was "read, scan, and fix .md files opened in Word".

Word cannot do it. The author confirmed the add-in does not activate on a `.md` file, which Word opens as plain text.
Measured with Word 16.0.20625 on throwaway files: one paragraph per source line, raw syntax, style "Plain Text"; saving
changes LF to CRLF, adds a byte-order mark to UTF-8 files, and saves a pure-ASCII file as Windows-1252, which garbles
any curly quote or long dash added to it. So Word is left out.

## What the website is

Looked at read-only; none of its content goes into this repository. A custom Python builder renders the files with
Python-Markdown (`extra`, `smarty`, `sane_lists`). Files are UTF-8, CRLF, no byte-order mark. There are no site-generator
tags; the printable download pages use some raw HTML. Counted over 56 content files: about 26,000 words are Markdown
text, and about 6,200 words of sentences sit in the settings block at the top or in `.yaml` files. The latter are most of
the words on the home, service and framework pages (the framework pages have no Markdown text at all).

## Goals

- A desktop icon, "Provenance check". Double-click it to choose a `.md` or `.yaml` file, or drop a file on it.
- The file opens in the browser: its text with underlines on the left, the same panel as in Word on the right.
- Everything the panel does in Word works there: scan, the three groups, per-paragraph and whole-passage rewrites,
  Replace, Keep / Declare, phrase hints, the em-dash fixer, rescanning one passage, Create rewrites for all, Settings.
- Replace changes the `.md` file and keeps its Markdown: links, bold, italics, code, headings, list markers.
- Scores describe what a reader of the web page sees, not the Markdown symbols.

## Not goals

- Editing text in the check page. The author edits in their own editor; the page picks the change up.
- Checking code, tables or HTML blocks.
- Checking a whole folder at once. `.mdx` files. Anything in Word.

## What would make this a failure

- A Replace that breaks or silently drops Markdown, or changes any part of the file it was not asked to change.
- "Nothing flagged" on a page that was never actually scored.
- Different results in Word or for `.docx` files as a side effect.

## Constraints

- Public repository: no manuscript titles or content in commits, tests or fixtures.
- Detection gates are never loosened (`MIN_RAW_GAIN`, `vet`, the cut-offs, the window size). This work only adds checks.
- Runs on this PC. Anything sent to an outside service stays opt-in, with the notice the panel already shows.
- Windows. No new third-party dependency (`markdown-it-py` already arrives with `rich`; declare it if used).

## Approaches considered

1. **Check page in the browser** (chosen by the author). Full fixing, the file on disk is the one checked and published,
   no conversion. The most work: the panel talks to Word directly.
2. **Round trip through Word**: convert to `.docx`, review with the add-in, write changes back. Less screen work, two
   extra steps per file, and write-back breaks when paragraphs are moved.
3. **Report only**: a command listing flagged passages by line. Smallest, but no rewrites.

The author picked 1 and asked for a desktop icon.

## Design

Everything below is the builder's call ("my call") unless the author is named.

### The icon and the launcher

`provenance check-install` creates the desktop shortcut (and `check-uninstall` removes it). It runs a small launcher
without a console window, with the checkout as its working folder (the service finds `calibration/` there).

The launcher: takes the file from its arguments, or shows the Windows file picker (`.md`, `.markdown`, `.yaml`; it starts in the
last folder used); starts the service if it is not running (in a minimised window the author can close, as today), and
shows that the detector is loading until it is ready; asks the service to open the file; opens the default browser at
the check page. A failure is shown in a message box, in plain words.

The icon is installed from the main checkout after this is merged: a worktree has no `calibration/` folder.

### The page

```
post.md · saved to disk                         [Undo last change] [Open another file]
┌─────────────────────────────────────────┬──────────────────────────────┐
│ A first heading                         │ Rewrites: on this PC       ⚙ │
│                                         │ [Scan]                       │
│ In today's fast-paced landscape,        │ 3 passages · 2 strong …      │
│ ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~         │                              │
│ organizations must align on shared      │ (the Word panel, unchanged)  │
│ goals.                                  │                              │
│                                         │                              │
│ ░ code block — not checked ░            │                              │
└─────────────────────────────────────────┴──────────────────────────────┘
```

The left column shows the file as readable text: headings, lists, quotes, bold, italics, links (shown, not clickable),
code and other unchecked parts greyed. Clicking an underline or a paragraph does what clicking in Word does.

### One panel, two hosts (my call)

The check page serves the same panel markup with a stand-in for Office.js that implements only the Word calls the panel
makes, over the Markdown file. The alternative, an adapter layer through `taskpane.js`, means reworking a file other work
is still changing.

The panel files (`taskpane.js`, `logic.mjs`, `taskpane.html`) get small host hooks where the stand-in cannot reach: the
wording that says "Word" or "reopen the document" (also in `notify.py`), the number of words checked, and "too short to
check" in place of "nothing flagged". In Word every string and behaviour stays as it is today, and tests hold that.

### Reading Markdown (service side, Python)

A new module turns a file into blocks, each knowing exactly which characters of the file it came from.

- One block per paragraph, list item, heading or quoted paragraph. A paragraph hard-wrapped over several lines is one
  block.
- A block's **text** is what a reader sees: no `#`, list markers, `**`, link addresses. This is what is scored, shown to
  the rewriter and matched by the panel, so the detector gets the same kind of text it was calibrated on, and Markdown
  symbols never count as stock phrasing.
- Not checked: fenced and indented code, tables, HTML blocks and comments, link definitions. They show greyed.
- Quotes are skipped from scoring, as quotations are in Word documents.

For the scan the service builds a temporary `.docx` from the blocks (heading and quote styles) and runs the existing
pipeline unchanged.

### The settings block and `.yaml` files (decided by the author)

The rule is the author's: **scan what will be posted on the website, and nothing else.** So the sentences there that
appear on a page are checked and fixed like the rest of the page, and hidden fields are not.

- Checked: text values of eight words or more. Shorter ones are labels, names, links and dates.
- Never checked, because a reader of the page does not see them (read from the site's templates): `description` and
  `seo_title` (search engines only), `price_range` (the author's note), `price_from`, `price_unit` and
  `assessment_credit` (pricing is switched off), and client quotes (`testimonials.yaml`, quoted words).
- A file marked `draft: true` is still checked: checking before posting is the point.
- The left column shows them first, each under its field name (summary, lede, when …), then the page text. They are pooled
  into passages with the page text.
- The picker also accepts `.yaml`, for the home page.
- Replace changes that one value and keeps its quoting style. The whole block is then read back the way the builder reads
  it: only that value may differ, or nothing is written. A value the writer cannot change safely is underlined and left
  for the author to edit.

### Short pages

Passages are 300 words, and a section under 150 words is not scored. Web pages have headings every few paragraphs, so a
`##` or lower heading does not start a new section in a Markdown file: the text under such headings is pooled.

A part is skipped only when its heading is exactly Sources, References, Bibliography, Works cited or Notes, up to the next
heading of the same or a higher level. The book rules that skip any title containing "index" or "copyright" do not apply:
on a web page they could drop a whole article.

The page says how many words were checked, and says "too short to check" rather than "nothing flagged" when nothing
could be scored.

### Writing a change back

- Only the characters of the changed block are rewritten. Encoding, byte-order mark, line endings and the rest of the
  file stay byte for byte. A hard-wrapped paragraph is wrapped again to its old width.
- Formatting is put back by code, never by the rewriter: each link, bold, italic, code or struck-out stretch is placed
  on the same words in the new text. Characters that would become Markdown by accident are escaped.
- Before saving, the new block is read back: its text must equal the rewrite and its formatting must match the old
  block's. If not, nothing is written.
- A rewrite that changes the linked, bold, italic or code words is set aside when it is written, with the reason, the
  way a rewrite that drops a number is today. The rewriter is told to keep those words. This is an added check.
- A paragraph holding an image, a footnote mark, inline HTML or a template tag (`{{ … }}`, `{% … %}`) is scored and
  underlined, but not auto-replaced: the panel says to edit it in your editor.
- If the file changed on disk, the service reads it again before writing; a changed paragraph is refused, as in Word.
- **Replace saves at once.** "Undo last change" takes back one button press (all the paragraphs of "Replace these 3", or
  every dash of "Change all"), and can be pressed again for the one before, while the page is open. It is refused if the
  file was edited elsewhere since. Afterwards the panel asks for a new Scan, and the review log records the replacement as
  undone, so a disclosure never lists text that is no longer in the file.
- A copy of the file as first opened is kept under `~/.provenance/addin/backups/`.

### Safety of the service

The browser never names a file. Opening a path needs a token the service writes for the launcher; the page gets a random
id for that file, and reads and writes only through it. The existing same-PC and same-origin checks apply. File text is
only ever put on the page as text, never as HTML.

### Review log

Kept per file path, as for Word documents.

## Testing

- Parsing and write-back with `pytest`, on made-up Markdown: every skipped construct, hard wraps, CRLF/LF/BOM, each kind
  of formatting, refusals, and "only the changed characters differ".
- The stand-in for Office.js with `node --test`, driving the panel's own functions where possible.
- Service routes: token and id checks, scan of a Markdown file, replace and undo.
- By hand: the icon, the picker and drop, and one scan-and-replace in the browser.

## Left to the builder

Module and route names, the look of the left column within the panel's existing style, the icon image (from the add-in's
own), how the page notices a change on disk.
