# Word add-in: task pane redesign

Status: approved 2026-12-07. Date: 2026-12-07.

## Intent

An expert usability review of the task pane found the author losing track of where they are and what
the pane is acting on. The pane is one long scrolling page: the passage card opens above the list,
out of sight; Settings opens below the footer; a passage can show four different numbers; and
developer instructions ("uv run provenance serve", "ollama pull", "calibration/sources.yaml") are
shown to the author.

The author reads the manuscript **in Word and clicks underlines as they reach them**. The pane
follows the page. The author's own requirement, from the design conversation: **the pane works on
one target at a time, and always says distinctly which part of the Word document it is reflecting.**
The original design's biggest confusion was not knowing what the pane applied to.

The interaction model, in one line:

> Click an underline (or the same item in the list) → that paragraph, sentence or phrase is the
> active work, named in the pane and in Word → act in the pane (Replace, Use, Keep, Declare,
> Dismiss) → the pane says what happened, right there, and offers Next.

## Goals

1. **Views that swap**, each filling the pane: List, Passage, Phrase hint, Settings, and the
   em-dash preview. Each view's heading takes focus when it opens.
2. **A "Showing in Word" box** at the top of the Passage and Phrase views: where the target is (section, paragraph
   n of m in the passage), a quote of its opening words, and prev/next paragraph. The box goes
   grey when Word's cursor leaves the target, and warns when the target was edited since the scan.
3. **One change at a time**: rewrites (and in-context sentence versions) are shown with one open and
   the rest folded to a single line that says how far each goes. Buttons name their target
   ("Replace paragraph 2 with this", "Use "look at"").
4. **One meter** instead of four numbers: Strong → Mild → ┃ flag line ┃ → Clear, plus "Your changes:
   N% of the way to clear". The × ratio appears once. Decimal scores go behind "Details".
5. **Rewrite status on every list item** ("2 rewrites ready", "Writing…", "In queue (#3)",
   "Ask Claude" / "Ask for rewrites", "No rewrite: see why", "Kept", "Declared AI-assisted",
   "Replaced", "Cleared") and a **Ready to replace** filter.
6. **The rewriter as two cards** ("On this PC: private, slow (minutes per paragraph)" / "Claude:
   fast, text leaves this PC, paid per use"), each with its model as a second choice, and an
   always-visible chip "Rewrites: on this PC" / "Rewrites: Claude, text leaves this PC".
7. **Messages where the action happened**: the list header carries only the scan summary and
   rewrite progress; a Replace, Use, Keep, Declare or Dismiss reports inside its own view.
8. **Plain words** throughout; no commands, file names or "untested" developer labels shown to the
   author; the word "cut-off" is gone ("the flag line", "clear").
9. Smaller items: Compare with original on a rewrite (changed words marked); [Next hint >] after a
   phrase swap and [Next marked paragraph >] after a Replace; a "Save the document first" banner at
   scan time; Fix all em dashes with a count and a preview; explanatory text behind an (i)
   disclosure; Word's dark theme respected.
10. Works at 320 px wide, from the keyboard alone, and with a screen reader.

## Non-goals

- Any change to detection, scoring, calibration, groups, gates or thresholds. Never loosen a gate.
- Any change to what leaves the PC. Claude still rewrites only paragraphs the author asks for
  (`RewriteQueue.on_request_only`, `sends_text`, `rewrites_on_request`); the confirm-the-notice and
  API-key steps in `Api.set_settings` stay exactly as strict.
- Real-time scoring while typing.
- A new UI framework or build step.

## Anti-goals (a failure even if it works)

- The pane acting on, or appearing to act on, something other than what it names.
- A change to the document made anywhere the pane cannot see it (Word's card swapping a phrase in
  by itself).
- A view switch that throws away a confirmation the author was part-way through without saying so,
  or that sends text off the PC.
- Hiding the "text leaves this PC" fact anywhere Claude is the rewriter.

## Constraints

- The pane is Office.js inside Word desktop (Windows, Microsoft 365). DOM behaviour, annotations,
  selection events and the theme can only be checked in Word; the author checks those by hand
  (list at the end).
- Display logic (wording, meter maths, badge choice, list order, filters, view navigation order)
  lives in `static/logic.mjs`, tested by `node --test tests/js/logic.test.mjs`. `taskpane.js` keeps
  Office.js calls and DOM wiring.
- No build step: plain HTML, CSS and ES modules, as today.
- The repository is public: no manuscript text in tests, fixtures or commits.

## Approaches

1. **Reorganise the existing plain HTML/JS pane into swapping views (chosen).** A small view
   switcher in `taskpane.js`, display logic in `logic.mjs`, one new batch request on the service.
   Changes the least that works today and adds nothing new to break.
2. **Rebuild on Fluent UI (React).** Native Office look, but adds a toolchain to a project with
   none and rewrites ~1,000 working lines for a look nobody asked for. Rejected.
3. **A page per view.** Navigating pages drops the in-memory scan and the rewrite timers. Rejected.

The author left the how to the builder; approach 1 is the builder's call.

## Design

### Frame (every view)

A sticky top bar: the **rewriter chip** (left) and a **gear** button "Settings" (right). The chip
is a button that opens Settings. In the List view the top bar also holds Scan/Rescan, the scan
summary line, the rewrite progress line and its bar. In Passage and Phrase views it holds the nav
row `< Back to list   3 of 14   Next >` (Phrase: `Next hint >`).

### List view

```
[Rescan]  Rewrites: on this PC        ⚙
14 passages · 22 phrase hints · 2:31
Writing rewrites: 3 of 9 · ~12 min left
▓▓▓▓▓░░░░░░░░░░
⚠ Save the document first: Keep and Replace are recorded against the file.
[All 14][Strong 5][Mild 6][Weak 3][Phrases 22]   ☐ Ready to replace (4)
● Strong · Chapter 3
"The landscape of modern leadership has shifted in ways that…"
[2 rewrites ready]
```

- **Page order** (by `word_index` of the passage's first paragraph; `window` as tie-break), in
  every tab. Tabs filter; they keep `aria-pressed`. The coloured dot names the group in text too.
- The **Ready to replace** checkbox narrows the passage tabs to passages with at least one
  paragraph whose rewrites are ready and not yet used; its count shows beside it.
- A passage that the author's replacements cleared keeps its place under its first group (as today)
  with the badge "Cleared".
- Items are buttons (Enter/Space), open the Passage view at the passage's first marked paragraph,
  and the pane selects that paragraph in Word.
- **Back to list** restores the scroll position and focuses the item the author came from.
- Tables, unmatched paragraphs and "Remove all underlines" sit at the bottom of the list in plain
  words ("3 passages in tables were not checked closely and are not underlined").
- The Phrases tab lists hints with their sentence; it has the **Fix all N em dashes…** button.
- Before any scan: a short welcome ("Scan this document to find passages that read like AI text")
  and the Scan button. If the service is not reachable: "The review service on this PC isn't
  running. Start it the way the setup guide shows, then [Try again]."

### Passage view

```
Rewrites: on this PC                    ⚙
< Back to list     3 of 14       Next >
▌SHOWING IN WORD
▌Chapter 3 · paragraph 2 of 4 in this passage
▌"The landscape of modern leadership has shifted in ways that…"
▌< Previous paragraph     Next paragraph >
Strong · 18× more common in AI text than in your writing
Strong ━━━━●━━━━ Mild ━━━━┃ Clear
Your changes: 40% of the way to clear
▸ Details
Why: few or no parentheses, as in AI text      (i)
Rewrites for this paragraph
▾ Rewrite 1 · gets the passage to clear
  …the shift [came faster] than most…
  [Replace paragraph 2 with this]   Compare with original
▸ Rewrite 2 · 60% of the way to clear
▸ Rewrite 3 · 35% of the way to clear
[Dismiss paragraph 2 for now]
Your decision (whole passage)
[Keep: my own writing]  [Declare AI-assisted]
```

- **Showing in Word** names the paragraph. When the pane navigates (list item, Next, prev/next
  paragraph, Show in Word) it **selects the whole paragraph** in Word so the highlight and the box
  agree. When the author got here by clicking in Word, the pane does not move their cursor.
- **Out of step**: on Word's selection change, if the cursor is in another flagged paragraph the
  pane switches to it (as today); if it is somewhere unflagged, the box goes grey: "Your cursor has
  left this paragraph. [Show it in Word]". If the shown paragraph's text no longer matches its
  scanned hash: "You've changed this paragraph since the scan; these rewrites are for the old text.
  Rescan to check it." and Replace is disabled.
- **What a Word event may interrupt** (builder's call, from the author's rule that the pane
  reflects the selection): while a write is in flight (Replace, Use, Change all, a decision) the
  pane stays put and catches up when it finishes. Otherwise an underline click always switches the
  pane. A cursor move into another flagged paragraph switches the List, Passage and Phrase views,
  but not Settings or the em-dash preview (those wait for Back or an underline click; nothing in
  either is applied before its confirm button). Sentence versions being written keep going on the
  service; returning to that hint shows them.
- **Next / 3 of 14** move through passages in page order **within the current tab and filter**,
  and select the next passage in Word.
- **"Clear" means under the flag line** (the chosen sensitivity's threshold), everywhere: in the
  meter, in "N% of the way to clear", in "gets the passage to clear" (the server's `clears`,
  `progress` and `toward` already measure to that line), and in the badge. The meter has three
  labelled zones, Strong | Mild ┃ Clear; the first stretch of Clear is a shaded band labelled
  "Weak: under the line, but close" (half the flag line up to the line). A passage whose
  replacements took it under the line shows the badge **"Clear"** whether the server now groups it
  Weak or None; the server's grouping does not change.
- **Meter position**: zone bounds come from the scan's thresholds (strict, the chosen sensitivity,
  half of it — the same ones the groups use). Within a zone the marker sits by probability, clamped
  inside the zone of the passage's group, so the marker never contradicts the group name (a Mild
  passage flagged only by smoothing, `smoothed_only`, stays in Mild — builder's call). Because the
  probability is flat near the top, once the author has replaced text the marker sits at
  `start + progress × (flag line − start)`, where `start` is where it sat at the scan, so the meter
  and "Your changes" always agree. A Weak passage has no "Your changes" line (it starts under the
  line). The meter is an element with `role="meter"`, an
  `aria-valuetext` such as "Strong, 40% of the way to clear", and visible text labels.
- **Details** (`<details>`): the probability now and at the scan, the flag line's probability for
  the chosen sensitivity, the raw ratio, the passage id, and which paragraphs drive the score.
- **Rewrites**: one open (`<details>` per rewrite, the first open; opening one closes the others).
  The summary line says how far it goes ("gets the passage to clear" / "N% of the way to clear" /
  "lowers the score"). **Compare with original** toggles a word diff (removed words struck through,
  added words marked), computed in `logic.mjs`.
- Body states, all inside the view: waiting ("In queue: 2 paragraphs ahead…"), writing, Ask
  (button text from `suggestButton`, with "Sends this paragraph to Anthropic; it leaves this PC."
  when Claude is the rewriter), unavailable (plain reason + Try again), none usable
  (`noRewriteText`), replaced, kept/declared, cleared.
- **After Replace**: the message in the view ("Replaced. The passage has moved 70% of the way to
  clear. Recorded in the review log.") and **[Next marked paragraph >]** (next marked, unreplaced
  paragraph in this passage, else the next passage).
- **Dismiss acts on the paragraph shown** (the author's choice), as today: it sits with the
  paragraph's actions, below the rewrites, labelled "Dismiss paragraph 2 for now". It hides that
  paragraph's underline for this session, records nothing, and shows "Dismissed. [Undo]" in the
  view; Undo puts the underline back. A dismissed paragraph can still be reached with prev/next
  paragraph (it shows "Dismissed. [Undo]"); [Next marked paragraph >] skips it. The passage stays in
  the list and in "3 of 14"; its badge reads "Dismissed" only when every marked paragraph in it is.
- Keep / Declare are labelled as acting on the whole passage; they report in the view.

### Phrase hint view

```
Rewrites: on this PC                    ⚙
< Back to list    5 of 22    Next hint >
▌SHOWING IN WORD
▌…before we [delve into] the numbers, it is worth…   [Show in Word]
Phrasing common in AI text                        (i)
"delve into": 12× more common in AI text than in your writing
Plainer options
look at   · sounds like you      [Use "look at"]
examine   · neutral              [Use "examine"]
[Suggest versions of this sentence]
[Remove this mark]
```

- Navigating to a hint selects **the exact words** in Word. Plainer options stay a short list (all
  act on the one highlighted phrase). Sentence versions, when asked for, show one open at a time,
  like rewrites.
- After Use: "✓ Changed to "look at"." and **[Next hint >]**, in the view.
- The (i) holds "A hint, not a finding: people use these too…".

### Em-dash preview (from the Phrases tab)

"Fix all 31 em dashes" → a view with Back: "31 changes, each to the punctuation its sentence
needs", a folded list of before → after excerpts (opening one shows it in Word), and
**[Change all 31] [Cancel]**. The result reports in the view: "Changed 31. 2 could not be found
(their paragraphs changed); Rescan. Use Undo in Word to reverse."

### Settings view

```
< Back
Settings
Where rewrites are written
(•) On this PC — Private, slow: minutes per paragraph
    Model: [gemma4 · slower ▾]
( ) Claude — Fast; text leaves this PC; paid per use
    Model: [Sonnet · fast, strong ▾]
How strict the scan is — how many of your own passages may be flagged by mistake:
( ) about 1 in 100  (•) about 3 in 100  ( ) about 5 in 100   Takes effect on the next scan.
☐ Also use my undated long documents as style examples
[Remove all underlines from the document]
Claude so far: 12 requests, …
```

- Two radio cards (a real radio group). Choosing Claude opens the existing confirm box under its
  card (notice, excerpts tick, key entry or "Using your saved key ending …", [I understand, use
  Claude] [Cancel]); nothing changes until confirmed, and the server keeps refusing without
  `acknowledged_notice` and a key. Cancel returns the radio to the current rewriter.
- If the local models cannot be listed: "The program that writes rewrites on this PC isn't
  running. Start it, then [Check again]." A model that is not installed: "not installed on this
  PC". No commands.
- Sensitivity moves here from the list header.
- Opening Settings remembers the view it came from; Back returns there. Word's selection changes
  do not pull the author out of Settings; clicking an underline does (an unconfirmed Claude choice
  is dropped and the radio returns, which the author sees on their next visit).

### Word's own card

Passage underlines already carry no suggestions. Phrase underlines lose theirs too, so the only
place a change is made is the pane (Word swapped those in without telling the pane). The card's
subtitle points to the pane ("Options are in the Provenance pane"). Whether Word can show no card
at all is checked in Word; if `popupOptions` can be left out cleanly, leave it out.

### Service

- New `GET /suggestion-states?scan_id=…` → `{"states": {hash: {"state", "ahead", "count",
  "refused": bool}}, "sends_text": bool}` for every paragraph in the scan, without rewrite texts.
  The list polls it with `/progress` (every 5 s while anything is pending or running).
- `/scan` adds `"thresholds": {"strong": strict, "flag": chosen, "weak": half of chosen}` — the
  values the groups are already cut at — for the meter.
- **Re-grading after a replacement** (builder's call): a rewrite's `score`, `clears` and `toward`
  were measured against the passage as it was at the scan. After another paragraph of the same
  passage is replaced, `GET /suggestions` re-grades that paragraph's rewrites against the passage's
  current text (the same `qualify` test, measured from the current raw score) before answering, so
  the fold lines agree with the meter. A rewrite that no longer lowers the score drops out, with
  the reason shown. The pane shows "Checking against your changes…" meanwhile.
- No gate or threshold moves; detection is untouched.

### Dark theme

Colours become CSS variables. Where `Office.context.officeTheme` is available the pane reads
`bodyBackgroundColor` / `bodyForegroundColor` and switches to the dark palette when the background
is dark; `prefers-color-scheme` is the fallback. Group colours keep 3:1 contrast on both.

### Accessibility

Each view is a `<section>` with an `<h2 tabindex="-1">` that takes focus on open; hidden views
are `hidden`. Status lines are `aria-live="polite"`; each view's message area is its own live
region. All controls are native buttons, radios, checkboxes or `<details>`; no hover-only
content (the list's hover pop-up is removed). Visible focus outlines. Buttons wrap at 320 px.

## Left to the builder

- Exact copy beyond what is quoted here, kept plain and short.
- The word-diff algorithm (word-level LCS is enough for a paragraph).
- How polling is arranged, as long as the open card redraws only when `cardKey` changes and focus
  survives polling.

## What the author checks in Word

1. Each view at the default pane width: nothing cut off, buttons wrap.
2. Click an underline → pane shows that passage; the Showing box quotes it. Click elsewhere → the
   box goes grey. Type in the paragraph → the "changed since the scan" warning.
3. Next / Back / list item select the paragraph (or phrase) in Word.
4. Tab through every view without the mouse; Enter/Space open items.
5. Word's phrase card no longer offers options.
6. Switch Word to the Black theme: the pane follows.
7. Settings: choose Claude → the notice and key steps appear; the chip changes only after confirm.
