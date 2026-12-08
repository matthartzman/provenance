# Word add-in: rewrites for a whole passage, and creating rewrites for all in the background

Status: draft for approval. Date: 2026-12-08.

## Intent

The author asked for rewrites on all six paragraphs of one passage, waited about three minutes for each
on this PC, and got the same answer six times: "The drafts written for this paragraph did not lower the
passage's score (0.67), so none is shown. This paragraph is one of 6 in the passage, so changing it alone
moves the score little."

That answer is correct, and it is useless. Each paragraph is rewritten on its own and tested inside its
passage with the other paragraphs unchanged; a draft is offered only if it lowers the passage's raw score
by at least `MIN_RAW_GAIN` (0.05). One paragraph is a sixth of that passage, so a good draft cannot clear
the bar alone. The drafts are kept on disk, but nothing ever tries them together.

The author also does not want to sit through minutes per paragraph, request by request, on a long
manuscript. They want to start the work once, be told how long it will take, close Word, and come back
when it is done.

So, two things:

1. **Rewrites for the whole passage.** (a) Combine the drafts already written for its paragraphs and offer
   the smallest set that gets the passage to clear. (b) As an option, rewrite the whole passage in one go.
2. **Create rewrites for all**, in the background, after a scan, with the time it will take shown first, a
   Windows notification when it is done, and the work picked up instantly when the author reopens the
   document and scans.

## Goals

1. A **"Rewrites for this passage"** section on the Passage view, above "Rewrites for this paragraph", for
   any passage of two or more paragraphs.
2. **(a) Combined drafts.** The service finds, from the drafts already written, the smallest set of
   paragraphs whose drafts together bring the passage to clear, and offers "Replace these N paragraphs".
   No new writing; seconds of scoring.
3. **Asking for a passage asks for all of it.** On a passage of several paragraphs, asking for rewrites
   asks for every paragraph of the passage that has none yet, with the total time shown ("6 paragraphs ·
   about 16 min on this PC").
4. **(b) Rewrite the whole passage in one go**: a button that is always offered for a passage of two or
   more paragraphs, with its time shown, and made prominent when (a) has nothing that clears.
5. **Replacing several paragraphs** at once: each is swapped in Word in turn and each is recorded in the
   review log exactly as a single Replace is today. Compare shows each paragraph's changes.
6. **Create rewrites for all**: after a scan, with the rewriter on this PC, a list-header button
   "Create rewrites for all: 212 paragraphs, about 9 h 25 min on this PC". It covers every paragraph of
   every flagged passage, Weak ones included.
7. While that runs the author may close Word; the service keeps working and keeps Windows from sleeping
   until it is done or stopped. When it finishes, a **Windows notification** says so. Reopening the
   document and pressing Scan shows everything written, instantly.
8. A **Stop** for that run.

## Non-goals

- Any change to detection, scoring, calibration, groups or thresholds. **Never loosen a gate:**
  `MIN_RAW_GAIN` stays 0.05 and applies to a combined set exactly as to one paragraph. The fact and
  stock-phrase vet (`vet`) applies to every paragraph of a combined set and of a whole-passage rewrite.
- **Email.** Sending mail needs an outside service and its own opt-in. Not now.
- **Create rewrites for all with Claude.** It would send the whole manuscript to Anthropic. With Claude as
  the rewriter the button is not offered, and Claude still writes only what the author asks for
  (`RewriteQueue.on_request_only`, `sends_text`, `rewrites_on_request`).
- Whole-passage rewrites (b) as part of Create rewrites for all. They would roughly double its time; (b)
  stays a per-passage choice.
- A change to how a single paragraph's own rewrites are judged or shown. Those that qualify alone are
  still listed under "Rewrites for this paragraph" as today.

## Anti-goals

- Anything that leaves the PC without the author asking, on a screen that says so.
- A combined offer that touches more of the author's text than it needs to.
- Replacing some paragraphs of a set and then failing on the rest, leaving the passage half-changed.
- A long run that silently stops (the PC slept, the rewriter switched, the service closed) with the
  pane still promising a time.

## Constraints

- Standing rule: anything sent to an outside service is opt-in with a clear notice. Under Claude, asking
  for a passage's rewrites, or for a whole-passage rewrite, sends **all of that passage's paragraphs**:
  the button and its note say so ("Ask Claude to rewrite these 6 paragraphs" / "Sends these 6 paragraphs
  to Anthropic; they leave this PC.").
- No new Python or JS dependencies, no build step (vanilla ES modules, Python stdlib HTTP API).
- Works at 320 px, from the keyboard alone, and with a screen reader; colours from the existing variables
  so the dark theme follows. Live regions announce state changes, never a ticking clock.
- The repository is public: no manuscript text or titles in commits, tests or fixtures.
- Tests: pytest with `-v -rfE`, output redirected to a log; JS with `node --test tests/js/*.test.mjs`.

## Approaches

Considered for "better rewrites" on a passage of several paragraphs:

- **(a) Combine the drafts already written.** Seconds of scoring, no new writing; the author still sees
  each paragraph's draft and replaces only the paragraphs needed. Cannot help when the drafts barely move
  the passage even together.
- **(b) Rewrite the whole passage in one go.** Likely to move the score more, since the model can change
  how the paragraphs read as one. One long request (about as long as writing every paragraph), and one
  bigger change to approve.
- **(c) Keep paragraph by paragraph**, changing only the background run. Leaves the author's actual
  problem in place.

**Chosen by the author: (a), with (b) as an option.** (a) is the default answer; (b) is always available
and is put forward when (a) has nothing that clears.

For notifying the author when the background run is done: a Windows notification from the service (local,
nothing sent) was chosen over email (an outside mail service and another opt-in).

## Design

### 1. Combined drafts (a)

Today `RewriteQueue._do` writes drafts for a paragraph, sets aside those that fail `vet`, and keeps only
those that pass `qualify` (lower the passage's raw score by at least `MIN_RAW_GAIN` on their own).

New: each paragraph's job also keeps its **best helpful draft**: of its drafts that pass `vet`, the one
that lowers the passage's raw score most when swapped in alone, as long as it lowers it at all, with that
gain. A paragraph with no such draft contributes nothing.

**The target** (builder check; my call): the next zone on the meter, so the offer and the meter never
disagree. A passage above the flag line (Strong or Mild) aims to get **under the line**, which is what a
single rewrite's `clears` means today. A passage already under the line (Weak) aims for **Clear**, below
half the cut-off, where `_rescore` drops it from the groups and the meter and badge say Clear. Weak
passages get "how far toward Clear" measured on the raw score from the same start, so `toward` is no longer
None for them. Copy names the zone reached: "→ under the line" or "→ Clear".

For a passage, the combination is:

1. Take every paragraph of the passage that has a best helpful draft. Order them by gain, largest first.
2. Add them one at a time, scoring the passage with all the drafts so far swapped in together. Stop at the
   first set that reaches the target: that is the offer. (Greedy by gain is the rule; it is close to the
   smallest set and costs at most one scoring per paragraph.)
3. If no set reaches it, the offer is the full set of helpful drafts, **if** together they lower the raw
   score by at least `MIN_RAW_GAIN`, and the pane says how far it goes ("58% of the way to clear").
4. Otherwise there is no combined offer.

The combination is worked out against the passage **as it is now**, and **kept on the server per
passage** (builder check; my call): it is recomputed when one of the passage's paragraphs finishes or a
Replace lands in it, not on every poll. While some of the passage's paragraphs are still being written the
pane says so ("3 of 6 paragraphs written so far"); the offer may improve as more arrive.

**The list shows passage offers** (builder check; my call; after an overnight run the passage offers are
the point): a passage with a combined offer or a ready whole-passage rewrite gets the badge "Rewrite for
the passage ready" and counts under Ready to replace, ahead of "No rewrite: see why". The rewrite states
the list polls carry this per passage.

Copy, in the "Rewrites for this passage" section:

```
Rewrites for this passage
┌───────────────────────────────────┐
│ Replace 3 of 6 paragraphs → Clear │
│ ¶2, ¶4, ¶5 · 0.67 → 0.41          │
│ [Replace these 3]  [Compare]      │
└───────────────────────────────────┘
[Rewrite the whole passage in one go]
 about 16 min on this PC
```

When there is no combined offer and every paragraph has been written: "Even together, the drafts for
these paragraphs do not lower the passage enough. Rewriting the whole passage in one go may." with the (b)
button made primary. The per-paragraph "did not lower the passage's score" message keeps its wording but
points up to the passage section instead of ending at "changing it alone moves the score little".

### 2. Asking for a passage

On a passage of two or more paragraphs, the on-request button asks for **every paragraph of the passage
that has no drafts yet** (queued together, in page order, ahead of background work), and shows the
total: "Suggest rewrites for this passage · 6 paragraphs · about 16 min on this PC". With Claude, the label
and note name what leaves the PC (see Constraints). A one-paragraph passage keeps today's button.

When some paragraphs were already written automatically (key paragraphs of Strong and Mild passages) and
others wait to be asked for, the passage section shows the combination from what exists and offers
"Write the other 3 paragraphs too · about 8 min".

The waiting box (from the progress fix, `waitingProgress`) shows the passage's progress: paragraphs
written so far, elapsed, time left.

### 3. Whole-passage rewrite (b)

A new kind of job in the same queue, keyed by the passage's paragraph hashes, done with the current
rewriter, cached on disk like paragraph drafts.

- The prompt carries the style excerpts and instructions as `rewrite_prompt` does, all the passage's
  paragraphs separated by blank lines, and asks for **exactly the same number of paragraphs**, separated
  by blank lines, about the same length as each.
- A reply with a different number of paragraphs is set aside, and the pane says so ("The rewrite came back
  as 4 paragraphs instead of 6, so it can't be placed; try again").
- Each paragraph of the reply goes through `vet` against its original; if any fails, the whole draft is set
  aside with the reason, as single drafts are today.
- It is offered when it lowers the passage's raw score by at least `MIN_RAW_GAIN`, with the same copy as a
  combined offer ("Replace all 6 paragraphs → Clear" or "…% of the way to clear"). Paragraphs the model
  returned unchanged are left out of the replacement.
- The time shown is the paragraph average times the number of paragraphs until whole-passage timings
  exist. Recording a separate average is the builder's call.
- With the rewriter on this PC it is queued like any requested work; with Claude it is on request and the
  button says what leaves the PC.

### 4. Replacing several paragraphs

"Replace these N paragraphs" (from (a) or (b)):

1. In Word, find every paragraph of the set and check each against the scan exactly as a single Replace
   does (`replaceAllowed`, tracked changes and comments counted). If **any** paragraph changed since the
   scan or is blocked, replace **none**, and say which one.
2. The service checks each paragraph's current text, as `/replace` does, before changing anything, and
   rescores the passage once with all of them.
3. Swap each paragraph in Word in turn. If a swap fails partway, put back the paragraphs already swapped
   and say so. Only when every swap has succeeded is each recorded in the review log with
   `record_replace`, as today.
4. The pane updates the passage (score, group, progress, new hashes) once, and offers the next step as a
   single Replace does.

Compare on a set opens each paragraph's word changes in turn.

### 5. Create rewrites for all

**Where:** the list header, after a scan, only with the rewriter on this PC, and only while some paragraph
of a flagged passage has no drafts yet.

**Label:** "Create rewrites for all: 212 paragraphs, about 9 h 25 min on this PC". The count is the
paragraphs still to write: those with drafts on disk for this rewriter are not counted. The time is that
count times `seconds_per_paragraph`; before any paragraph has been timed, "212 paragraphs, a few minutes
each on this PC".

**Confirm** (inline, under the button): "This writes rewrites for every flagged paragraph on this PC. You
can close Word; keep the Provenance service window open. The PC won't go to sleep until it's done. When
it's finished, Windows will tell you: reopen the document and press Scan." [Start] [Cancel]

**While running:**
- Every paragraph of every flagged passage, Weak included, is queued behind anything the author asks for
  meanwhile. A request from the author always goes first.
- The existing rewrite progress line in the list header shows it (counts, elapsed, time left), plus a
  **Stop** button. Stop returns paragraphs not yet started to "waiting to be asked for"; the one in hand
  finishes.
- The service asks Windows not to sleep (stdlib `ctypes` call to `SetThreadExecutionState`) and lets go
  when the run finishes, is stopped, or the service exits.
- Switching the rewriter to Claude stops the run (as `set_rewriter` already turns pending work into
  "on request"); the progress line says so.

**When it finishes:** a Windows notification from the service: "Provenance: rewrites are ready for
<document file name> (212 paragraphs). Reopen it and press Scan." Shown only for a Create rewrites for
all run, not for single requests. If a notification can't be shown, nothing else fails.

**When it fails** (builder check; my call): if the rewriter on this PC stops answering (a job ends
"unavailable" because of `OllamaError` or `OSError`), the run **pauses** instead of racing through the
remaining paragraphs. Paragraphs not yet written go back to waiting, keep-awake is released, and a
notification says "Provenance: rewriting stopped after 37 of 212 paragraphs: the program that writes
rewrites on this PC isn't responding." The list header then shows that, with **Resume** in place of the
button (the remaining count and time). A single paragraph's own failure that is not the rewriter being
down (the generic `except` in `_do`) is skipped and the run carries on. Stop, or switching to Claude, ends
the run with no notification: the author did it, and the pane says so.

A run belongs to the document it was started from (its file path); the notification names that file.

**Coming back:** the author reopens the document and presses Scan. The service still holds the jobs (by
paragraph text) if it kept running; if it was restarted, the drafts on disk are found and graded again (no
new writing). Paragraphs edited since have new text and need writing again: they are counted in the
button if the author wants another run.

### Edits made in Word while Provenance runs

Added after approval, from the author's question. Most of this is how it already works. Two gaps it
found are fixed here (marked **New**).

- **During a scan.** The scan reads the document once, when Scan is pressed. Edits made while it scores
  are not in the results. Underlines go only on paragraphs whose text still matches (found by text, nearest
  to where they were). A paragraph edited meanwhile gets no underline until the next scan.
- **The open paragraph is edited after the scan.** The Showing box says it changed, and Replace is
  disabled. The service refuses too (`STALE`). Its drafts are for the old text; Scan again to get drafts
  for the new text.
- **New: another paragraph of the same passage is edited.** Today a Replace is graded and logged against
  the passage as it was scanned, so the score it reports can be wrong. Now every Replace (one paragraph, a
  set, or a whole-passage rewrite) sends the passage **as it is in Word now**. Those are the Word paragraphs
  at the same places relative to the one being replaced, since a passage is consecutive paragraphs. The
  service grades the rewrite against that passage before changing anything. If it no longer lowers the
  passage by `MIN_RAW_GAIN`, nothing is replaced and the pane says "Your edits elsewhere in this passage
  changed what this rewrite does: it no longer lowers the score. Scan this passage again for rewrites of it
  as it is now." Otherwise the replacement goes in, and the score and review log use the passage as it
  really is.
- **Paragraphs added or removed.** Paragraphs are found by their text, so moving text around does not
  misplace a Replace. Which paragraphs make up a passage stays as scanned until the next scan.
- **Edits while rewrites are written** (one request or Create rewrites for all). Work continues on the text
  as scanned. On the next scan, unchanged paragraphs pick up their drafts at once; changed ones count as
  new work. Combined offers are always worked out against the passage as it is at that scan, so a draft's
  gain measured in an old passage never carries over.
- **New: a scan during a Create rewrites for all run.** Paragraphs of that document that are still waiting
  and no longer appear in it (edited or deleted) are taken out of the run, so the PC does not spend minutes
  on text that is gone. The run's count and time left update.
- **Edits while Word is closed** (the document edited elsewhere, or by an older copy). The same as the
  previous two: the next scan finds what still matches.

### Scan this passage again

Added after approval (the author asked whether the rescan could be just the passage). A button in the
message above and in the "You've changed this paragraph since the scan" warning. It takes seconds, not a
whole-document scan.

- Reads the passage from Word as it is now, scores it, and sets its group, meter and, for a Strong or Mild
  passage, which paragraphs drive it; updates the underlines and that passage's phrase hints.
- Keeps the rewrites of unchanged paragraphs, graded again against the new passage; queues new ones only
  for changed paragraphs, by the usual rules (under Claude nothing is sent until asked).
- The passage's boundaries stay as scanned. Text moved in or out, and the neighbouring passages, wait for a
  full scan; so can a flag that a full scan gives a passage because its neighbours are flagged. No gate is
  loosened: the next full scan is the final word.
- If paragraphs were added or removed inside the passage, it says so and asks for a full scan instead of
  scoring the wrong text.
- Records nothing in the review log (your own edits are not replacements); a Keep or Declare answer stays.

### Server pieces

- `RewriteQueue`: keep each job's best helpful draft and its gain; a passage combination function; a
  whole-passage job kind with its prompt, paragraph split, vet and cache; "queue all" with a run marker,
  Stop, and a done hook used for the notification and the keep-awake release.
- API: a passage-level read (its combined offer, its whole-passage job state, how many of its paragraphs
  are written), a passage-level request, a whole-passage request, a several-paragraph replace, and
  start/stop/status for Create rewrites for all. Endpoint names and shapes are the builder's call.

## Testing

- Combination: the smallest clearing set is chosen; drafts with no gain are left out; a set that lowers by
  less than `MIN_RAW_GAIN` is not offered; drafts that fail `vet` never enter; recomputed after a Replace.
- Whole-passage job: paragraph count mismatch set aside with its reason; vet failure of one paragraph sets
  the draft aside; unchanged paragraphs are left out of the replacement; cache hit does no writing.
- Several-paragraph replace: one stale paragraph means none replaced; each replaced paragraph logged.
- Create rewrites for all: count excludes cached paragraphs; author requests go first; Stop; switching to
  Claude stops it; keep-awake set and released (injected, not the real Windows call, in tests);
  notification hook called once at the end of a run and never for single requests.
- Pane: copy for every state above (JS tests), checked in the scratchpad harness at 320 px and in dark mode.

## Left to the builder

- Endpoint names and payload shapes.
- How the Windows notification is raised without a new dependency (for example PowerShell's toast APIs),
  as long as nothing leaves the PC.
- Whether whole-passage timings get their own average.
- The exact layout of the passage section and the Compare view for a set, within the sketch above.
