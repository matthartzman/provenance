# Phrase alternatives: design

**Why.** A blue phrase hint tells the author that a phrase is stock AI phrasing, but offers no way out. Like Grammarly,
the hint should offer replacements, graded by how much they sound like the author rather than like AI text.

**Approach (chosen: both).** (1) Alternatives from an editable list, instant, on the Word card and in the panel.
(2) "Suggest in context": the rewriter writes the sentence three ways, in the panel only. Considered: list only
(fast, but no help for patterns that need a sentence rewrite); rewriter only (fits the sentence, but slow, and its
text must be logged, so it can never go on the card).

## 1. List alternatives

- `data/alternatives.yaml`: for each lexicon phrase, three or more plain alternatives; for patterns, alternatives
  keyed by the matched text where a mechanical swap works:
  - `—` (em dash, with the spaces around it): comma, semicolon, colon.
  - Sentence-opening connectors (`Moreover,`, `However,` ...): plainer openers ("Also,", "But", ...).
  - Colon lead-in: a full stop instead of the colon (computed).
  - `**bold**` markers: the text without them (computed).
  - Not offered: "not just X, but Y", lists of three, a question answered at once, numbered or bulleted items,
    `[Placeholder]` text. These need a sentence rewrite or the author's own words: use "Suggest in context".
- Grading, from the same samples as the phrase hints (the author's writing and `calibration/ai`), per 10,000 words,
  with half a hit added to each side:
  - at least twice as common in the AI samples, with 3 or more AI hits: never offered;
  - fewer than 3 hits in both samples together: "too rare to grade";
  - the author's rate at least the AI samples' rate: "sounds like you";
  - otherwise: "neutral".
  - Order: sounds like you (most used by the author first), neutral, too rare. The best three are shown.
- The first letter follows the original's case.
- The card carries the three as suggestions; Word swaps one in when clicked. The panel shows the same three with their
  grade and counts, and a Use button. Not logged: a dictionary swap is not AI-written text.

## 2. Suggest in context

- A panel button on every phrase hint, patterns included. The rewriter (the one chosen in settings, so the Claude
  opt-in and its notice still apply) gets the sentence holding the phrase, the author's style excerpts if allowed,
  and is asked for three versions that avoid the phrase.
- Versions that still hold a marked phrase or pattern, or that match the original, are dropped.
- Grading across the versions: where the paragraph is in a flagged passage, by how far each moves that passage
  toward the cut-off on the raw score (as the paragraph rewrites are judged); otherwise not graded.
- It runs as a background job; the panel polls and shows elapsed time. If the rewriter is busy with a paragraph, the
  job waits for it.
- Use swaps the sentence in (the whole paragraph is rewritten in Word, as Replace does, with the same checks for
  footnotes and tracked changes) and logs it in the review log as a sentence swap with its words and rewriter.
- The disclosure counts sentence swaps beside paragraph swaps: "N paragraph(s) and M sentence(s), about W words, ...".

## Decided by the builder

File layout, the sentence splitter, prompt wording, the exact list of alternatives (the author edits it).

## Non-goals

Grades on the card (cards show plain text). Logging list swaps. Alternatives for the patterns listed as not offered.
