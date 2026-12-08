# Markdown Check Page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A desktop icon opens a `.md` or `.yaml` website file in the browser with the Word add-in's own panel, and Replace changes the file without breaking it.

**Architecture:** The service parses the file into blocks that remember their exact character ranges, scans a temporary `.docx` built from what a reader sees, and writes changes back into those ranges. The browser page is the existing task pane running on a small stand-in for Office.js (`md-word.mjs`), with the file shown beside it.

**Tech Stack:** Python 3 standard library, PyYAML, python-docx (all present); plain ES modules; `pytest`, `node --test`.

**Spec:** `docs/superpowers/specs/2026-12-08-markdown-check-page-design.md`

## Global Constraints

- Public repository: no website or manuscript content in commits, tests or fixtures; every sample is made up.
- Never loosen a detection gate (`MIN_RAW_GAIN`, `vet`, cut-offs, window size). Only add checks.
- Word and `.docx` behaviour and wording stay exactly as today; existing tests pass unchanged.
- Windows. No new third-party dependency.
- Only the changed characters of a file change: encoding, byte-order mark, line endings kept.
- Anything sent off the PC stays opt-in behind the existing notice.
- The browser never names a file path; file text reaches the page only as escaped text.
- Tests: `uv run pytest -v -rfE > <scratchpad>/pytest_<label>.txt 2>&1` (background if long); `node --test tests/js/*.test.mjs`.
- Commit messages end with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. No push, no merge.

## Review Focus

- The same paragraph twice in one file: Replace changes the one shown, not the first (Task 2).
- The file saved from another editor between Scan and Replace: the author's edit is never overwritten (Task 4).
- The file read-only or locked: a plain error, nothing half-written (Task 2).
- A rewrite holding line breaks or Markdown characters (`*`, `[`, a leading `1.`): never creates formatting or new blocks (Task 1, Task 2).
- An empty file, a settings block alone, or an unclosed `---`: a plain message, no crash (Task 2).

---

### Task 1: Inline Markdown to reader's text and back

**Files:**
- Create: `src/provenance/addin/mdinline.py`
- Test: `tests/test_addin_mdinline.py`

**Interfaces — Produces:**
- `Span(kind: str, start: int, end: int, open: str, close: str)`, frozen; `kind` is `bold|italic|strike|code|link`; offsets are into the reader's text.
- `Inline(text: str, spans: tuple[Span, ...], locked: str)`; `locked` is `""` or why it cannot be rewritten automatically.
- `parse_inline(source: str) -> Inline`
- `place_spans(old: Inline, new_text: str) -> Optional[list[Span]]`
- `render_inline(text: str, spans: list[Span]) -> Optional[str]`

- [ ] **Step 1: Failing tests**

```python
def test_reader_text_drops_syntax_and_keeps_spans():
    p = parse_inline("Read the **short** guide to [our plan](/plan/) and `run.py`, *today*.")
    assert p.text == "Read the short guide to our plan and run.py, today."
    assert [(s.kind, p.text[s.start:s.end]) for s in p.spans] == [("bold", "short"), ("link", "our plan"), ("code", "run.py"), ("italic", "today")]
    assert p.locked == ""

@pytest.mark.parametrize("src", ["See ![a chart](c.png) here.", "Note[^1] this.", "An <span>odd</span> one.", "Value {{ name }} here."])
def test_what_cannot_be_rewritten_is_locked(src):
    assert parse_inline(src).locked

def test_underscores_and_asterisks_inside_words_are_text():
    assert parse_inline("Set max_file_size to 3 * 4 today.").text == "Set max_file_size to 3 * 4 today."

def test_spans_move_to_the_same_words():
    old = parse_inline("We **always** write [the plan](/p/) first.")
    assert place_spans(old, "First, we always draft a plan.") is None  # the linked words are gone
    new = "Before anything else, we always write the plan."
    assert render_inline(new, place_spans(old, new)) == "Before anything else, we **always** write [the plan](/p/)."

def test_text_that_looks_like_markdown_is_escaped():
    out = render_inline("Use *stars* and [brackets](x) as typed.", [])
    assert parse_inline(out).text == "Use *stars* and [brackets](x) as typed." and not parse_inline(out).spans

@pytest.mark.parametrize("text", ["1. Not a list.", "# Not a heading.", "- Not a bullet.", "> Not a quote."])
def test_a_line_start_never_becomes_a_block(text):
    out = render_inline(text, [])
    assert "\\" in out[:3] and parse_inline(out).text == text
```

- [ ] **Step 2:** Run `uv run pytest tests/test_addin_mdinline.py -v`; expect import failure.
- [ ] **Step 3: Implement.** A single left-to-right scanner: backslash escapes, code spans, images, inline and reference links (`[t][r]`, delimiters kept in `open`/`close`), `<http…>` autolinks, `**`/`__`, `*`/`_` (CommonMark flanking: no emphasis inside a word for `_`, none for a delimiter followed or preceded by space), `~~`. Images, footnote marks, HTML tags, entities and `{{`/`{%` set `locked`. `place_spans` finds each span's words at the same occurrence number, else their only occurrence, else returns `None`. `render_inline` tries no escaping, then escapes, and returns `None` unless `parse_inline(result)` gives exactly the asked text and spans.
- [ ] **Step 4:** Tests pass.
- [ ] **Step 5:** Commit `Markdown: read inline text as a reader sees it, and put formatting back`.

### Task 2: The file: blocks, `.docx` for scanning, writing back

**Files:**
- Create: `src/provenance/addin/mdfile.py`
- Test: `tests/test_addin_mdfile.py`

**Interfaces — Consumes:** Task 1. **Produces:**
- `Refused(ValueError)`
- `Block(kind, text, spans, start, end, locked, checked, field, level)`; `kind` is `heading|paragraph|item|quote|value|other`; `start:end` are the characters of the source holding the block's inline text; `other` (code, table, HTML, link definition) is display only.
- `MarkdownFile(path: Path)`: `path`, `name`, `version -> str` (sha1 of the bytes), `reload()`, `blocks`, `paragraphs() -> list[str]` (every block that is not `other`, in order; a block's index in this list is its paragraph index), `view() -> dict` (`{"name","path","version","items":[{"kind","text","spans":[{"kind","start","end"}],"field","checked","index"}],"paragraphs"}`; `index` is None for `other`), `docx_bytes() -> bytes`, `preview(old_text: str, new_text: str) -> None` (raises `Refused`), `write(index: int, expect: str, new_text: str) -> bytes` (returns the file's bytes from before), `restore(data: bytes)`.

- [ ] **Step 1: Failing tests.** One made-up sample holding: front matter, `#` and `##` headings, a hard-wrapped paragraph, bullets with a continuation line, a numbered list, a `>` quote, a fenced block, an indented block, a table, an HTML block, a link definition, a `## Sources` part followed by `## Next`.

```python
def test_blocks_and_what_is_checked(sample):
    f = MarkdownFile(sample)
    checked = [b.text for b in f.blocks if b.checked]
    assert "A paragraph wrapped over two source lines." in checked
    assert not any("code inside" in t or "| a |" in t or "Quoted line" in t or "A cited source" in t for t in checked)
    assert "Text after the sources part." in checked

@pytest.mark.parametrize("eol,bom", [("\r\n", b""), ("\n", b""), ("\r\n", b"\xef\xbb\xbf")])
def test_only_the_changed_characters_differ(tmp_path, eol, bom):
    src = eol.join(["---", "title: T", "---", "", "First paragraph here.", "", "- **Bold** item stays.", ""])
    p = tmp_path / "a.md"; p.write_bytes(bom + src.encode())
    f = MarkdownFile(p)
    f.write(f.paragraphs().index("First paragraph here."), "First paragraph here.", "A new first paragraph.")
    assert p.read_bytes() == bom + src.replace("First paragraph here.", "A new first paragraph.").encode()

def test_the_copy_shown_is_the_one_changed(tmp_path):
    # "Same line here." twice: write(index of the second) leaves the first untouched

def test_a_hard_wrapped_paragraph_is_wrapped_to_its_old_width(tmp_path):
    # every new line is no longer than the longest old line; a list item's continuation keeps its indent

def test_line_breaks_in_a_rewrite_stay_one_block(tmp_path):
    # write(..., "One.\n\n# Two") leaves the same number of blocks; text is "One. # Two"

def test_dropping_a_link_is_refused_and_nothing_is_written(tmp_path):
    # preview() and write() raise Refused naming the linked words; bytes unchanged

def test_a_read_only_file_gives_a_plain_error(tmp_path):
    # chmod read-only: write raises Refused("... could not be saved ..."), bytes unchanged, no temp file left

@pytest.mark.parametrize("src", ["", "---\ntitle: T\n---\n", "---\ntitle: T\n"])
def test_nothing_to_check_does_not_crash(tmp_path, src):
    # blocks list has nothing checked; docx_bytes() loads; an unclosed settings block raises Refused with the reason on open

def test_docx_for_scanning(sample, tmp_path):
    # load(docx) body texts == ["This page", *paragraphs]; headings are level 3; quotes and Sources parts have style "Quote"
```

Write each commented test as real code with those assertions.

- [ ] **Step 2:** Run; expect import failure.
- [ ] **Step 3: Implement.** Decode `utf-8-sig`, else `cp1252`; encode back the same way. A line scanner over `splitlines(keepends=True)` that records character offsets (no Markdown library). Skip titles: heading text, case ignored, exactly one of `sources|references|bibliography|works cited|notes`, until a heading of the same or higher level. `write` re-reads the file first, refuses unless `normalise(blocks[index].text) == normalise(expect)` ("This paragraph changed since the scan; Rescan."), collapses whitespace in the new text, places spans, renders, re-parses the whole result and refuses unless every other block is unchanged and this one reads as asked; saves through a temporary file and `os.replace`. A `locked` block is refused with its reason plus ": edit it in your editor.".
- [ ] **Step 4:** Tests pass.
- [ ] **Step 5:** Commit.

### Task 3: Settings-block and `.yaml` sentences

**Files:**
- Create: `src/provenance/addin/mdvalues.py`
- Modify: `src/provenance/addin/mdfile.py`
- Test: `tests/test_addin_mdvalues.py`

**Interfaces — Consumes:** `Block`, `parse_inline`, `Refused`. **Produces:**
- `HIDDEN = {"description", "seo_title", "price_range", "price_from", "price_unit", "assessment_credit", "quote", "attribution"}`
- `MIN_WORDS = 8`
- `value_blocks(source: str, begin: int, end: int) -> list[Block]` (`kind="value"`, `field` = the key, offsets into `source` covering the scalar including its quotes)
- `replace_value(source: str, begin: int, end: int, block: Block, rendered: str) -> str`

`MarkdownFile` lists value blocks first (front matter of a `.md`, or the whole of a `.yaml`); `write` uses `replace_value` for them.

- [ ] **Step 1: Failing tests**

```python
FM = '''---
title: Short title
summary: A made-up summary sentence that is long enough to be checked.
lede: "Another made-up sentence, quoted, with a colon: still one value here."
note: Part one: an unquoted value with a colon that the site builder allows.
description: Eight or more words that only search engines will ever read here.
price_range: a private note about money that is long enough to count
when:
  - The first made-up list item is a sentence worth checking here.
  - short one
long: |
  A block value written over two lines is scored
  but never rewritten automatically by the tool.
---
Body text.
'''
```

Assertions: fields found are exactly `summary, lede, note, when, long`; `long` is locked; writing `summary`, `lede`, `note` and the list item each changes only that value's characters, keeps double quotes where there were some, and the result parses (after the builder's colon forgiveness) to the old data with that one value changed; a new text with `: ` or a leading `"`/`[`/`#` is quoted; a `.yaml` file with nested mappings works the same; a `testimonials`-style `quotes: [{quote: …}]` yields nothing.

- [ ] **Step 2:** Run; expect failure.
- [ ] **Step 3: Implement.** `yaml.compose` gives each scalar's start and end marks. Reproduce the site builder's rule first (a plain value containing `": "` or ending in `":"` is single-quoted) and map marks on those lines back to the original value's characters. Block scalars and values spanning lines are locked. `replace_value` keeps the quoting style, upgrades a plain value to double quotes when plain would not read back, then verifies by reloading both versions and comparing the data.
- [ ] **Step 4:** Tests pass, Task 2's too.
- [ ] **Step 5:** Commit.

### Task 4: The service: open, read, scan, write, undo, the page

**Files:**
- Create: `src/provenance/addin/mdsession.py`
- Modify: `src/provenance/addin/api.py`, `src/provenance/addin/server.py`, `src/provenance/addin/ledger.py`
- Test: `tests/test_addin_mdapi.py`

**Interfaces — Consumes:** `MarkdownFile`. **Produces:**
- `Sessions(home: Path)`: writes `home/"launch.token"` and keeps it in `token`; `open(path) -> str`; `get(doc) -> MarkdownFile`; `by_path(path) -> Optional[MarkdownFile]`; `write(doc, index, expect, text, group: str)`; `can_undo(doc) -> bool`; `undo(doc) -> list[tuple[str, str]]` (`(before_hash, after_hash)` per write undone). On first open a copy goes to `home/"backups"/<name>.<time>.<ext>`.
- `ledger.record_undo(led: dict, before_hash: str, after_hash: str) -> None`
- Routes: `POST /md/open {token, path}` → `{"doc"}` (403 on a wrong token; 400 for a suffix other than `.md .markdown .yaml .yml`); `GET /md/read?doc=` → `view()` plus `"doc"`, `"can_undo"` (404 unknown doc); `POST /md/write {doc,index,expect,text,group}` → same as read, 409 `{"error"}` on `Refused`; `POST /md/undo {doc}` → same as read; `POST /md/pick {}` → 204 and starts the launcher's picker (`Api.picker`, replaced in tests).
- `GET /check.html` (server.py): `taskpane.html` with the office.js script tag replaced by `<link rel="stylesheet" href="check.css">` and `<script type="module" src="md-word.mjs"></script>`.
- `POST /scan`: when `sessions.by_path(doc_path)` is a file, reload it and use its `docx_bytes()` and `paragraphs()` instead of what was sent.

- [ ] **Step 1: Failing tests**, with the `service` fixture and `call` helper from `test_addin_api.py`: wrong token 403 and no session; open/read round trip; `read` never returns without a known doc; scan of a long made-up `.md` returns passages whose paragraphs all have a `word_index`; a 60-word page returns `words_scored == 0`; write then `undo` restores the bytes exactly; two writes with one `group` undo together, different groups one at a time; undo refused (409) after the file was edited outside; **write refused after an outside edit to that paragraph, and the outside edit survives**; `record_undo` turns the history event into `"replaced, then undone"` and `disclosure_markdown` no longer counts it; `/check.html` has no `appsforoffice` and `/taskpane.html` is unchanged.
- [ ] **Step 2:** Run; expect failures.
- [ ] **Step 3: Implement.** Undo keeps a stack of `(group, bytes_before, version_after, hashes)`; it is refused unless the file's version equals `version_after`. `record_undo` renames matching events in flags, uncertain and `edits`, and returns an item to `"open"` when no `"replaced"` event remains.
- [ ] **Step 4:** Run the new tests and `tests/test_addin_api.py`; all pass.
- [ ] **Step 5:** Commit.

### Task 5: Rewrites that keep formatting

**Files:**
- Modify: `src/provenance/addin/rewrite.py`, `src/provenance/addin/api.py`, `src/provenance/addin/mdsession.py`, `src/provenance/addin/notify.py`
- Test: `tests/test_addin_mdapi.py`, `tests/test_addin_rewrite.py`, `tests/test_addin_notify.py`

**Interfaces — Produces:**
- `rewrite_prompt(paragraph, excerpts, keep: Sequence[str] = ())`, `whole_prompt(paragraphs, excerpts, keep: Sequence[str] = ())`; with `keep` they add `Keep these words exactly as they are, once each: "a"; "b".`; without, the prompt is byte-identical to today's.
- `RewriteQueue.keep_words: Callable[[str], list[str]]` (default returns `[]`).
- `Sessions.keep_words(text) -> list[str]`, `Sessions.set_aside(original, candidate) -> Optional[str]`: `'changed the words that carry a link or formatting ("x")'`, or `'is for a paragraph holding inline HTML, an image or a footnote, which you edit yourself'`.
- In `Api`, `queue.vet` is today's `vet`, then `set_aside`.

- [ ] **Step 1: Failing tests:** prompt unchanged without `keep`, lists the words with it; a rewrite dropping linked words is refused with that reason and one keeping them is offered; `vet`'s own reasons still win; `/replace`, `/replace-set` and `/phrase-replace` on a Markdown scan answer 409 and record nothing when `preview` refuses; `run_end_message` for a `.md` or `.yaml` path ends "Open it again with Provenance check and press Scan.", and for a `.docx` is as today.
- [ ] **Step 2:** Run; expect failures.
- [ ] **Step 3: Implement.** The three replace routes call `preview(old, new)` before touching the ledger.
- [ ] **Step 4:** All add-in tests pass.
- [ ] **Step 5:** Commit.

### Task 6: The stand-in for Office.js

**Files:**
- Create: `src/provenance/addin/static/md-word.mjs`
- Test: `tests/js/md-word.test.mjs`

**Interfaces — Consumes:** the `/md/*` routes. **Produces:**
- `createHost({ docId, api, onChange })` → `{ Office, Word, view(), refresh(), annotations(), selected(), select(index), clickAnnotation(id), newGesture() }`; `api(path, body?)` resolves to the JSON or throws with the service's `error`.
- On a page with `?doc=`, the module sets `globalThis.PROVENANCE_PAGE = true`, `globalThis.Office`, `globalThis.Word`, and starts the view (Task 7).

The surface to implement is exactly what `taskpane.js` calls: `Office.onReady`, `Office.context.document.{url, getFileAsync, addHandlerAsync}`, `Office.context.requirements.isSetSupported`, `Office.FileType`, `Office.AsyncResultStatus`, `Office.EventType`; `Word.run`; `ctx.sync`; `ctx.document.{body.paragraphs, getSelection().paragraphs.getFirst(), getAnnotationById(id), onAnnotationClicked.add}`; on a paragraph `text, load, select, insertText, insertAnnotations, search, getRange, getTrackedChanges, footnotes, endnotes, fields, contentControls`; on a range `text, load, select, insertText, expandTo, getComments, getHyperlinkRanges`; on an annotation `delete, critiqueAnnotation.range`.

- [ ] **Step 1: Failing tests** with a fake `api` holding a list of paragraphs: `paraHash` of what `Word.run` reads matches; `insertText` on a paragraph writes `{index, expect, text, group}` on `sync`; a search range's `insertText` writes the spliced paragraph; a refused write makes `sync` reject with the service's words and the paragraph keeps its old text; the blocker collections load with `items.length === 0`; annotations are listed, deleted, and clicking one calls the handler with its id; writes after one `newGesture()` share a group; `getFileAsync` yields zero slices.
- [ ] **Step 2:** Run `node --test tests/js/md-word.test.mjs`; expect failure.
- [ ] **Step 3: Implement.** Each `Word.run` reads `/md/read` once; writes queue until `sync`, then run in order, each answer replacing the cached view.
- [ ] **Step 4:** Tests pass.
- [ ] **Step 5:** Commit.

### Task 7: The page, and the pane's host wording

**Files:**
- Create: `src/provenance/addin/static/md-view.mjs`, `src/provenance/addin/static/check.css`
- Modify: `src/provenance/addin/static/logic.mjs`, `taskpane.js`, `md-word.mjs`
- Test: `tests/js/md-view.test.mjs`, `tests/js/logic.test.mjs`, `tests/js/copy.test.mjs`

**Interfaces — Produces:**
- `viewHtml(view, annotations, selected) -> string` (pure; every character of file text escaped)
- `logic.say(text, page = !!globalThis.PROVENANCE_PAGE) -> string`
- `scanSummary(passages, seconds, count, onRequest, short = false)`, `statusLine(passages, hints, when, short = false)`; `short` gives `Too short to check: a page needs about 150 words of text.` in place of "nothing flagged".

Page wording (page mode only): "Showing in Word" → "Showing on the page"; "Show it in Word" → "Show it on the page"; "Use Undo in Word" → "Use Undo last change"; "in Word" → "on the page"; "close Word" → "close this page"; "reopen the document" → "open the file again"; "the document" → "the file".

- [ ] **Step 1: Failing tests:** `say(x, false) === x` for every string in `COPY`; no string through `say(x, true)` contains `/\bWord\b/`; `viewHtml` escapes `<script>`, wraps annotated characters in `<mark data-ann>`, greys `other` and unchecked blocks, labels values with their field; `statusLine(0, 0, "now", true)` says too short and `statusLine(0, 0, "now")` is as today.
- [ ] **Step 2:** Run `node --test tests/js/*.test.mjs`; expect failures.
- [ ] **Step 3: Implement.** In page mode the pane's scan note ends "N words checked." (from `out.words_scored`). The bar above the file: name, "Saved to disk", **Undo last change** (disabled without one; after it, `location.reload()` with the message "Undone. Press Scan again." kept in `sessionStorage`), **Open another file** (`POST /md/pick`). Two columns, file left, pane 360px right. Poll `/md/read` every 3 s and re-render when `version` changes. Pass `short` to the two functions from `out.words_scored === 0` in page mode only; apply `say` where `taskpane.js` and `taskpane.html` strings name Word or the document.
- [ ] **Step 4:** All JS tests pass.
- [ ] **Step 5:** Commit.

### Task 8: The launcher and the desktop icon

**Files:**
- Create: `src/provenance/addin/launch.py`
- Modify: `src/provenance/addin/install.py`, `src/provenance/cli.py`
- Test: `tests/test_addin_launch.py`, `tests/test_addin_install.py`

**Interfaces — Produces:**
- `launch.service_state(port) -> str` (`down|loading|ready`), `launch.request_open(port, token, path) -> str`, `launch.main(argv: list[str] | None = None) -> int`
- `install.write_ico(out: Path) -> Path` (an `.ico` holding the PNGs in `static/`), `install.create_check_shortcut(root: Path, home: Path = ADDIN_HOME, run=subprocess.run) -> bool`, `install.remove_check_shortcut(run=subprocess.run) -> bool`
- CLI `check-install`, `check-uninstall`

- [ ] **Step 1: Failing tests:** `main([path])` against a fake service opens the browser at `https://localhost:47811/check.html?doc=<id>`; a service that is down is started once, then polled; a 404 on `/md/open` shows "close its window and try again"; a cancelled picker exits 0 and starts nothing; the shortcut script passes paths in environment variables (never inside the script text), targets `pythonw.exe` with `-m provenance.addin.launch`, sets the working folder to `root`; `write_ico` output starts `00 00 01 00`; `check-install` refuses a folder without `calibration/model.json`.
- [ ] **Step 2:** Run; expect failures.
- [ ] **Step 3: Implement.** Picker and "Loading the detector…" window with `tkinter`; messages with `ctypes` `MessageBoxW`; the service starts as `python -m provenance.cli serve` in a minimised new console; last folder kept in `home/"launch.json"`. The shortcut goes to `[Environment]::GetFolderPath('Desktop')` through `WScript.Shell`, as `Provenance check.lnk`.
- [ ] **Step 4:** Tests pass.
- [ ] **Step 5:** Commit.

### Task 9: README and an end-to-end run

**Files:**
- Modify: `README.md`

- [ ] **Step 1:** Add a short section: `uv run provenance check-install`, what the page checks and skips, Replace saves at once, Undo, backups.
- [ ] **Step 2:** Full runs of both test commands; read the log.
- [ ] **Step 3:** Start a service from this worktree on a spare port with the main checkout's calibration, open a made-up page in the built-in browser, scan, replace, undo; compare the file's bytes before and after.
- [ ] **Step 4:** Commit.
