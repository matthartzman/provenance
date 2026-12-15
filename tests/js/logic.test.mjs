import { test } from "node:test";
import assert from "node:assert/strict";
import {
  pageOrder, visiblePassages, stepIn, positionText, nextMarkedParagraph, stepHint, shouldFollow,
  colourFor, groupCounts, joinSlices, normalise, paraHash, replaceAllowed, rewriteLabel, replacedText, meterPosition, meterModel, ratioLine, detailsRows, METER,
  readyToReplace, badgeFor, wordDiff, opening, showingWhere, rewriterChip, REWRITER_CARDS, COPY, isDarkColour, editedVersionOf, statusLine, toBase64, wordText,
  passageNowIndexes, rescanText, replaceHints, offerLine, offerDetail, replaceSetLabel, passageAsk, wholeAsk, noComboText, passageWait,
  createAllLabel, resumeLabel, runLine, saveProblem, errorText, passageLoading, paragraphNote, passageNote, replaceStep, wholeResult, whyLine, typeCounts, typeCell, startHere, clearedHits, passageMarked, hasRhythmReason, paraBadge,
} from "../../src/provenance/addin/static/logic.mjs";

test("normalise and hash match the Python side", async () => {
  assert.equal(normalise("Key  questions\u00a0\n  second line "), "Key questions\nsecond line");
  assert.equal(await paraHash("Key  questions\u00a0\v  second line "), "f32e7b7ef91b7d78"); // provenance.addin.core.para_hash
  assert.equal(wordText("a\vb\r\nc"), "a\nb\nc");
});

test("joinSlices keeps every byte in order", () => {
  const out = joinSlices([new Uint8Array([1, 2]), new Uint8Array([3]), new Uint8Array([4, 5, 6])]);
  assert.deepEqual([...out], [1, 2, 3, 4, 5, 6]);
  assert.equal(toBase64(new Uint8Array([104, 105])), "aGk=");
});

test("group counts", () => {
  const c = groupCounts([{ group: "strong" }, { group: "mild" }, { group: "mild" }, { group: "weak" }], [{}]);
  assert.deepEqual(c, { strong: 1, mild: 2, weak: 1, tables: 1 });
});

test("rewrite labels and the after-Replace message say clear, never cut-off", () => {
  assert.equal(rewriteLabel({ clears: true, score: 0.41 }), "gets the passage to clear");
  assert.equal(rewriteLabel({ clears: false, toward: 0.38 }), "moves the passage 38% of the way to clear");
  assert.equal(rewriteLabel({ clears: false, toward: 0.001 }), "moves the passage 1% of the way to clear");
  assert.equal(rewriteLabel({ clears: false, toward: null }), "lowers the passage's score");
  assert.equal(replacedText({ clears: true }), "Replaced. The passage is now clear. Recorded in the review log.");
  assert.equal(replacedText({ clears: false, progress: 0.7 }), "Replaced. The passage has moved 70% of the way to clear. Recorded in the review log.");
  assert.equal(replacedText({ clears: false, progress: null }), "Replaced. Recorded in the review log.");
});

test("colours by group", () => {
  assert.equal(colourFor("strong"), "Red");
  assert.equal(colourFor("mild"), "Berry");
  assert.equal(colourFor("weak"), "Lavender");
});

test("replace is blocked by footnotes and other things it would delete, and by edits since the scan", () => {
  const clean = { currentHash: "h", scannedHash: "h", footnotes: 0, endnotes: 0, comments: 0, fields: 0, hyperlinks: 0, contentControls: 0, revisions: 0 };
  assert.deepEqual(replaceAllowed(clean), { ok: true, why: "" });
  const fn = replaceAllowed({ ...clean, footnotes: 1 });
  assert.equal(fn.ok, false);
  assert.match(fn.why, /a footnote.*edit this one by hand/);
  assert.deepEqual(replaceAllowed({ ...clean, currentHash: "x" }), { ok: false, why: "This paragraph changed since the scan; Rescan." });
  assert.match(replaceAllowed({ ...clean, revisions: 2, hyperlinks: 1 }).why, /a link, a tracked change/);
});

import { nearestIndex, uploadTooLarge } from "../../src/provenance/addin/static/logic.mjs";

test("replace is blocked when Word could not check for footnotes and the rest", () => {
  const info = { currentHash: "h", scannedHash: "h", footnotes: -1, endnotes: 0, comments: 0, fields: 0, hyperlinks: 0, contentControls: 0, revisions: 0 };
  const r = replaceAllowed(info);
  assert.equal(r.ok, false);
  assert.match(r.why, /could not check for footnotes/);
});

test("a moved paragraph is looked for nearest to where it was, not the first copy", () => {
  assert.equal(nearestIndex(["a", "x", "b", "c", "x", "d"], "x", 5), 4);
  assert.equal(nearestIndex(["a", "x", "b"], "x", 0), 1);
  assert.equal(nearestIndex(["a", "b"], "x", 1), -1);
});

test("documents too large to send are caught before uploading", () => {
  assert.equal(uploadTooLarge(70 * 1024 * 1024), false);
  assert.equal(uploadTooLarge(80 * 1024 * 1024), true);
});

import { clockText, leftText, rewriteEstimate, scanEstimate, timerText } from "../../src/provenance/addin/static/logic.mjs";

test("the scan estimate comes from the stretches scored so far", () => {
  assert.deepEqual(scanEstimate({ phase: "reading", done: 0, total: 0, elapsed: 2 }), { percent: 0, remaining: null });
  assert.deepEqual(scanEstimate({ phase: "scoring", done: 2, total: 8, elapsed: 30 }), { percent: 25, remaining: 90 });
  assert.deepEqual(scanEstimate({ phase: "finishing", done: 8, total: 8, elapsed: 120 }), { percent: 100, remaining: null });
});

test("the rewrite estimate counts the paragraph in hand and never runs backwards past zero", () => {
  const base = { ready: 3, total: 9, seconds_per_paragraph: 240 };
  assert.deepEqual(rewriteEstimate({ ...base, running_for: 60 }), { percent: 36, remaining: 1380 });
  assert.deepEqual(rewriteEstimate({ ...base, running_for: 300 }), { percent: 44, remaining: 1212 }); // slower than usual: held at 95% of one
  assert.deepEqual(rewriteEstimate({ ...base, seconds_per_paragraph: null, running_for: 10 }), { percent: 33, remaining: null });
  assert.deepEqual(rewriteEstimate({ ready: 9, total: 9, seconds_per_paragraph: 240, running_for: null }), { percent: 100, remaining: 0 });
  assert.equal(rewriteEstimate({ ready: 0, total: 0 }), null);
});

test("times read plainly", () => {
  assert.equal(clockText(65), "1:05");
  assert.equal(clockText(3725), "1:02:05");
  assert.equal(leftText(null), "estimating time left…");
  assert.equal(leftText(40), "under a minute left");
  assert.equal(leftText(1380), "about 23 min left");
  assert.equal(leftText(4500), "about 1 h 15 min left");
  assert.equal(timerText("Scanning", { percent: 25, remaining: 90 }, 30), "Scanning: 25% · 0:30 elapsed · about 2 min left");
});

import { pinpointSummary, pinpointText } from "../../src/provenance/addin/static/logic.mjs";

test("pinpointing estimates from its own phase and says plainly which paragraphs matter", () => {
  assert.deepEqual(scanEstimate({ phase: "pinpointing", done: 3, total: 9, elapsed: 60, phase_elapsed: 30 }), { percent: 33, remaining: 60 });
  const passage = { score: 0.95, spread: false, paragraphs: [{ key: true }, { key: false }, { key: true }] };
  assert.equal(pinpointSummary(passage), "2 of 3 paragraphs drive the score");
  assert.equal(pinpointSummary({ ...passage, spread: true }), "spread evenly over 3 paragraphs");
  assert.equal(pinpointSummary({ score: 0.9, spread: false, paragraphs: [{ key: true, drop: null }] }), "");
  assert.equal(pinpointText({ key: true, drop: 1.2, toward: 0.3 }, passage),
    "Leaving this paragraph out would move the passage 30% of the way to clear: it is one of the paragraphs driving the score.");
  assert.equal(pinpointText({ key: false, drop: 0.1, toward: 0.03 }, passage),
    "Leaving this paragraph out would move the passage only 3% of the way to clear: rewrite the marked paragraphs first.");
  assert.equal(pinpointText({ key: true, drop: 0.4, toward: null }, passage), "It is one of the paragraphs driving the score.");
  assert.equal(pinpointText({ key: true, drop: 0.01, without: 0.94 }, { ...passage, spread: true }),
    "No single paragraph stands out: the whole passage reads this way.");
  assert.equal(pinpointText({ key: true, drop: null, without: null }, passage), "");
});

import { noRewriteText, rewriteProgress, scanStep, scanSummary } from "../../src/provenance/addin/static/logic.mjs";

test("the rewrite progress says what is happening and what to do meanwhile", () => {
  const p = { ready: 3, total: 9, rewriter: "gemma4:latest" };
  let r = rewriteProgress({ ...p, elapsed: 273, seconds_per_paragraph: null, running_for: 231 });
  assert.equal(r.head, "Writing suggested rewrites – 3 of 9 paragraphs ready");
  assert.equal(r.detail, "gemma4:latest · writing paragraph 4 for 3:51 · 4:33 elapsed · time left shows once a paragraph has been timed");
  assert.match(r.hint, /No need to wait/);
  r = rewriteProgress({ ready: 5, total: 7, rewriter: "qwen2.5:7b", elapsed: 37, seconds_per_paragraph: null, running_for: 37 });
  assert.equal(r.detail, "qwen2.5:7b · writing paragraph 6 · 0:37 elapsed · time left shows once a paragraph has been timed");  // one clock, not two
  r = rewriteProgress({ ...p, elapsed: 273, seconds_per_paragraph: 240, running_for: 60 });
  assert.equal(r.detail, "gemma4:latest · 36% · 4:33 elapsed · about 23 min left");
  r = rewriteProgress({ ...p, ready: 9, elapsed: 2000, seconds_per_paragraph: 240, running_for: null });
  assert.deepEqual(r, { head: "", detail: "Suggested rewrites ready for all 9 paragraphs (took 33:20, gemma4:latest).", hint: "", done: true });
  r = rewriteProgress({ ...p, elapsed: null, seconds_per_paragraph: null, running_for: null });
  assert.equal(r.detail, "gemma4:latest · starting");
  assert.equal(rewriteProgress({ ready: 0, total: 0 }), null);
});

test("scan steps are numbered 1 to 3", () => {
  assert.deepEqual(scanStep(null, null, 3), { head: "Scanning – Step 1 of 3", detail: "sending the document to the service on this PC · 0:03" });
  assert.equal(scanStep({ phase: "reading", elapsed: 5 }).head, "Scanning – Step 1 of 3");
  assert.deepEqual(scanStep({ phase: "scoring", done: 12, total: 40, elapsed: 21 }, { percent: 30, remaining: 50 }),
    { head: "Scanning – Step 1 of 3", detail: "12 of 40 stretches · 30% · 0:21 elapsed · under a minute left" });
  assert.equal(scanStep({ phase: "pinpointing", done: 3, total: 8, elapsed: 30 }, { percent: 37, remaining: 90 }).head, "Analyzing – Step 2 of 3");
  assert.equal(scanStep({ phase: "finishing", elapsed: 40 }).head, "Loading – Step 3 of 3");
  assert.deepEqual(scanStep({ phase: "marking" }), { head: "Loading – Step 3 of 3", detail: "underlining the findings in Word" });
  // a later scan has no loading step of its own: two steps
  assert.equal(scanStep({ phase: "scoring", done: 1, total: 4, elapsed: 2 }, { percent: 25, remaining: 6 }, 0, false).head, "Scanning – Step 1 of 2");
  assert.equal(scanStep({ phase: "pinpointing", done: 1, total: 2, elapsed: 3 }, { percent: 50, remaining: 3 }, 0, false).head, "Analyzing – Step 2 of 2");
  assert.deepEqual(scanStep({ phase: "marking" }, null, 0, false), { head: "Analyzing – Step 2 of 2", detail: "underlining the findings in Word" });
  assert.equal(scanStep(null, null, 1, false).head, "Scanning – Step 1 of 2");
});

test("the scan summary counts passages and the paragraphs that get rewrites", () => {
  const passages = [
    { group: "strong", paragraphs: [{ key: true }, { key: false }, { key: true }] },
    { group: "mild", paragraphs: [{ key: true }] },
    { group: "weak", paragraphs: [{ key: true }, { key: true }] },
  ];
  assert.equal(scanSummary(passages, 102, 2),
    "Scan 2 took 1:42: 3 passages flagged. Rewrites are written for their 3 marked paragraphs in Strong and Mild passages; Weak ones on request.");
  assert.equal(scanSummary([], 40, 1), "Scan 1 took 0:40: nothing flagged.");
});

test("when no draft lowered the score, say why instead of pointing at the tip again", () => {
  const passage = { score: 0.95, paragraphs: [{}, {}, {}] };
  assert.equal(noRewriteText(passage),
    "The drafts written for this paragraph did not lower the passage's score (0.95), so none is shown. This paragraph is one of 3 in the passage, so changing it alone moves the score little.");
  assert.equal(noRewriteText({ score: 0.95, paragraphs: [{}] }),
    "The drafts written for this paragraph did not lower the passage's score (0.95), so none is shown.");
});

import { phraseLine } from "../../src/provenance/addin/static/logic.mjs";

test("a phrase mark says how much more common it is in AI text than in your writing", () => {
  assert.equal(phraseLine({ phrase: "furthermore", label: "furthermore", ratio: 21.9, own_hits: 3, ai_hits: 105 }),
    '"furthermore": 22× more common in the AI samples than in your writing');
  assert.equal(phraseLine({ phrase: "delve", label: "delve", ratio: 16.7, own_hits: 0, ai_hits: 11 }),
    '"delve": 11 times in the AI samples; never in your writing');
  assert.equal(phraseLine({ phrase: "contrast_frame", label: '"not just X, but Y" framing', ratio: 14.1, own_hits: 11, ai_hits: 223 }),
    '"not just X, but Y" framing: 14× more common in the AI samples than in your writing');
});

test("only the selected group is underlined; All findings underlines everything", async () => {
  const { underlined } = await import("../../src/provenance/addin/static/logic.mjs");
  assert.equal(underlined("all", "strong"), true);
  assert.equal(underlined("all", "phrases"), true);
  assert.equal(underlined("strong", "strong"), true);
  assert.equal(underlined("strong", "mild"), false);
  assert.equal(underlined("strong", "phrases"), false);
  assert.equal(underlined("phrases", "phrases"), true);
  assert.equal(underlined("phrases", "weak"), false);
});

test("a passage the author answered says so, in the list and in the detail", async () => {
  const { decisionText } = await import("../../src/provenance/addin/static/logic.mjs");
  assert.equal(decisionText("kept"), "Kept: you said this is your own writing. Recorded in the review log.");
  assert.equal(decisionText("disclosed"), "Declared AI-assisted. The disclosure report will list it. Recorded in the review log.");
  assert.equal(decisionText(undefined), "");
});

test("each alternative says how it is graded, in plain words", async () => {
  const { alternativeLine } = await import("../../src/provenance/addin/static/logic.mjs");
  assert.equal(alternativeLine({ text: "Explore", grade: "yours", own_per_10k: 4, ai_per_10k: 1.2 }),
    "sounds like you: 4 per 10,000 words in your writing, 1.2 in the AI samples");
  assert.equal(alternativeLine({ text: "Dig", grade: "neutral", own_per_10k: 0.5, ai_per_10k: 0.8 }),
    "neutral: 0.5 per 10,000 words in your writing, 0.8 in the AI samples");
  assert.equal(alternativeLine({ text: "x", grade: "rare", own_per_10k: 0, ai_per_10k: 0 }), "too rare in the samples to grade");
  assert.equal(alternativeLine({ text: "note. The", grade: "rare", computed: true }), "the same words, punctuated plainly");
  assert.equal(alternativeLine({ text: ": ", grade: "rare", computed: true, why: "a short ending: a colon introduces it" }), "a short ending: a colon introduces it");
});

test("an in-context version says how far it moves its passage, or that it is not graded", async () => {
  const { contextLabel, contextWaitText } = await import("../../src/provenance/addin/static/logic.mjs");
  assert.equal(contextLabel({ toward: 0.25 }), "moves the passage 25% of the way to clear");
  assert.equal(contextLabel({ toward: 0 }), "does not move the passage's score");
  assert.equal(contextLabel({ toward: null }), "not in a flagged passage, so not graded");
  assert.equal(contextWaitText({ elapsed: 75, rewriter: "gemma4:latest" }), "Writing three versions of this sentence with gemma4:latest · 1:15");
});

test("sentenceSpan matches the Python side", async () => {
  const { sentenceSpan } = await import("../../src/provenance/addin/static/logic.mjs");
  const t = "First one. Moreover, the barn fell. Last.";
  const [s, e] = sentenceSpan(t, 11, 20);
  assert.equal(t.slice(s, e), "Moreover, the barn fell.");
  assert.deepEqual(sentenceSpan("No stop here", 3, 7), [0, 12]);
});

test("usageLine sums Claude token use for the settings panel", async () => {
  const { usageLine } = await import("../../src/provenance/addin/static/logic.mjs");
  assert.equal(usageLine({ requests: 0 }), "");
  assert.equal(usageLine({ requests: 12, input_tokens: 30412, output_tokens: 5120 }),
    "Claude so far: 12 request(s), 30,412 tokens sent, 5,120 written back (counted on this PC, for estimating the cost).");
});

test("moveHash carries a paragraph's panel state to its new text after a word swap", async () => {
  const { moveHash } = await import("../../src/provenance/addin/static/logic.mjs");
  const entry = { para: { hash: "old", text: "a" }, passage: {} };
  const S = { byHash: new Map([["old", entry]]), annIds: new Map([["old", ["id1"]]]), hashByAnn: new Map([["id1", "old"]]),
    sugg: new Map([["old", { state: "ready" }]]), fetched: new Set(["old"]), dismissed: new Set(), current: "old" };
  assert.equal(moveHash(S, "old", "new", "b"), entry);
  assert.deepEqual([...S.byHash.keys()], ["new"]);
  assert.deepEqual(entry.para, { hash: "new", text: "b" });
  assert.deepEqual(S.annIds.get("new"), ["id1"]);
  assert.equal(S.hashByAnn.get("id1"), "new");
  assert.equal(S.sugg.get("new").state, "ready");
  assert.ok(S.fetched.has("new") && !S.fetched.has("old"));
  assert.equal(S.current, "new");
  assert.equal(moveHash(S, "missing", "x", "c"), null);  // a paragraph outside every passage: nothing to carry
});

import { cardKey, suggestButton, waitingProgress } from "../../src/provenance/addin/static/logic.mjs";

test("drafts set aside say why and what a rewrite must keep", () => {
  const passage = { score: 0.95, paragraphs: [{}, {}] };
  assert.equal(noRewriteText(passage, ["dropped 2012", "added an em dash"]),
    "No draft for this paragraph could be used: one dropped 2012; one added an em dash. A rewrite has to keep every number and name and add no stock phrasing. This paragraph is one of 2 in the passage, so changing it alone moves the score little.");
  assert.ok(noRewriteText(passage, []).startsWith("The drafts written for this paragraph did not lower"));
});

test("waiting text and the ask button say where the text goes", () => {
  assert.deepEqual(suggestButton({ sends_text: true }),
    { label: "Ask Claude to rewrite this paragraph", note: "Sends this paragraph to Anthropic; it leaves this PC." });
  assert.deepEqual(suggestButton({ sends_text: false }), { label: "Suggest rewrites", note: "Written on this PC; takes a few minutes." });
  assert.equal(suggestButton({ sends_text: false, seconds_per_paragraph: 160 }).note, "Written on this PC; takes about 3 min.");
});

test("a paragraph being written shows its clock, a bar and the time left, ticking between polls", () => {
  const s = { state: "running", sends_text: false, running_for: 40, left: 120, seconds_per_paragraph: 160 };
  const w = waitingProgress(s);
  assert.equal(w.head, "Writing suggestions for this paragraph");
  assert.equal(w.detail, "0:40 elapsed · about 2 min left");
  assert.equal(w.percent, 25);
  assert.match(w.hint, /appear here when ready.*No need to wait/);
  const later = waitingProgress(s, 20);  // 20 s since the service last answered
  assert.equal(later.detail, "1:00 elapsed · about 2 min left");
  assert.equal(later.percent, 38);
});

test("a paragraph running past the usual time says so instead of 0 min left", () => {
  const w = waitingProgress({ state: "running", sends_text: false, running_for: 150, left: 10, seconds_per_paragraph: 160 }, 30);
  assert.equal(w.detail, "3:00 elapsed · longer than usual (about 3 min); still writing");
  assert.equal(w.percent, 95);
});

test("with nothing timed yet the clock still runs and the time left waits for a first paragraph", () => {
  const w = waitingProgress({ state: "running", sends_text: false, running_for: 70, left: null, seconds_per_paragraph: null });
  assert.equal(w.detail, "1:10 elapsed · usually a few minutes on this PC; time left shows once a paragraph has been timed");
  assert.equal(w.percent, null);
  assert.match(waitingProgress({ state: "running", sends_text: true, running_for: 5, left: null }).detail, /Claude usually takes under a minute/);
});

test("a paragraph waiting its turn says how many are ahead and about when it will be ready", () => {
  assert.deepEqual(
    [waitingProgress({ state: "pending", ahead: 2, left: 400, seconds_per_paragraph: 160 }, 40)].map((w) => [w.head, w.detail, w.percent])[0],
    ["Waiting its turn: 2 paragraphs ahead of this one", "about 6 min until ready", null]);
  assert.equal(waitingProgress({ state: "pending", ahead: 1, left: 300 }).head, "Waiting its turn: 1 paragraph ahead of this one");
  assert.equal(waitingProgress({ state: "pending", ahead: 0, left: 50 }).head, "Next in line");
  assert.equal(waitingProgress({ state: "pending", ahead: 0, left: 50 }).detail, "under a minute until ready");
  assert.match(waitingProgress({ state: "pending", ahead: 0, left: null, sends_text: false }).detail, /usually a few minutes a paragraph on this PC/);
});

test("the card is redrawn only when what it shows changes", () => {
  const a = { state: "pending", ahead: 3, rewrites: [], reason: "", refused: [] };
  assert.equal(cardKey(a), cardKey({ ...a }));
  assert.notEqual(cardKey(a), cardKey({ ...a, ahead: 2 }));
  assert.notEqual(cardKey(a), cardKey({ ...a, state: "ready", rewrites: [{ text: "x", score: 0.4 }] }));
  assert.equal(cardKey(undefined), "none");
});

test("with Claude chosen the summary says rewrites come only on request", () => {
  const passages = [{ group: "strong", paragraphs: [{ key: true }] }];
  assert.equal(scanSummary(passages, 30, 1, true),
    "Scan 1 took 0:30: 1 passage flagged. Open a paragraph and ask Claude for rewrites; nothing is sent until you do.");
});

// ------------------------------------------------------------------ page order and navigation

const P = (id, group, idxs, extra = {}) => ({ id, group, first_group: group, window: idxs[0] ?? 99,
  paragraphs: idxs.map((i, n) => ({ hash: `${id}-${n}`, word_index: i, key: true })), ...extra });

test("passages are listed in page order whatever their group", () => {
  const ps = [P("a", "strong", [40]), P("b", "weak", [3]), P("c", "mild", [12]), P("d", "mild", [])];
  assert.deepEqual(pageOrder(ps).map((p) => p.id), ["b", "c", "a", "d"]);
});

test("tabs filter by group or by the group a passage started in; ready-only narrows further", () => {
  const ps = [P("a", "strong", [1]), P("b", "mild", [2]), P("c", "weak", [3], { first_group: "mild" })];
  assert.deepEqual(visiblePassages(ps, { filter: "mild", readyOnly: false }, {}, new Set()).map((p) => p.id), ["b", "c"]);
  const states = { "a-0": { state: "ready", count: 2 } };
  assert.deepEqual(visiblePassages(ps, { filter: "all", readyOnly: true }, states, new Set()).map((p) => p.id), ["a"]);
  assert.deepEqual(visiblePassages([], { filter: "all", readyOnly: false }, {}, new Set()), []);
});

test("next and previous stop at the ends; position reads n of m", () => {
  const list = [{ id: "a" }, { id: "b" }, { id: "c" }];
  assert.equal(stepIn(list, "b", 1).id, "c");
  assert.equal(stepIn(list, "c", 1), null);
  assert.equal(stepIn(list, "a", -1), null);
  assert.equal(positionText(list, "b"), "2 of 3");
  assert.equal(positionText(list, "zz"), "");
});

test("next marked paragraph skips unmarked, replaced and dismissed ones", () => {
  const p = { paragraphs: [{ hash: "1", key: true }, { hash: "2", key: false }, { hash: "3", key: true, replaced: true },
    { hash: "4", key: true }, { hash: "5", key: true }] };
  assert.equal(nextMarkedParagraph(p, "1", new Set(["4"])), "5");
  assert.equal(nextMarkedParagraph(p, "5", new Set()), null);
});

test("next hint skips dismissed and changed ones", () => {
  assert.equal(stepHint([{}, {}, {}, {}], 0, 1, new Set([1, 2])), 3);
  assert.equal(stepHint([{}, {}], 1, 1, new Set()), null);
  assert.equal(stepHint([{}, {}, {}], 2, -1, new Set([1])), 0);
});

test("the pane follows Word: always on an underline click, on a cursor move only in the reading views, never mid-change", () => {
  assert.equal(shouldFollow({ view: "settings", busy: false, cause: "click" }), true);
  assert.equal(shouldFollow({ view: "settings", busy: false, cause: "cursor" }), false);
  assert.equal(shouldFollow({ view: "dashes", busy: false, cause: "cursor" }), false);
  assert.equal(shouldFollow({ view: "passage", busy: false, cause: "cursor" }), true);
  assert.equal(shouldFollow({ view: "passage", busy: true, cause: "click" }), false);
});

// ------------------------------------------------------------------ the meter

const T = { strong: 0.95, flag: 0.9, weak: 0.45 };

test("the meter places a passage in its group's zone, the flag line between Mild and Clear", () => {
  assert.equal(meterPosition(1, T), 0);
  assert.equal(meterPosition(0.9, T), 0.65);
  assert.equal(meterPosition(0, T), 1);
  assert.deepEqual(METER.mild, [0.35, 0.65]);
  const m = meterModel({ group: "mild", first_group: "mild", score: 0.88, first_score: 0.88, smoothed_only: true }, T);
  assert.equal(m.zone, "mild");
  assert.ok(m.position >= 0.35 && m.position <= 0.65);  // smoothed-only Mild stays in Mild
  assert.equal(m.changes, "");
  const w = meterModel({ group: "weak", first_group: "weak", score: 0.6, first_score: 0.6 }, T);
  assert.equal(w.label, "Weak: under the line, but close");
  assert.equal(w.changes, "");
  assert.ok(w.position >= 0.65 && w.position <= 0.82);
});

test("when the score is flat at the top, the meter moves with the author's progress and agrees with Your changes", () => {
  const m = meterModel({ group: "strong", first_group: "strong", score: 0.99, first_score: 0.99, progress: 0.4 }, T);
  const start = meterPosition(0.99, T);
  assert.ok(Math.abs(m.position - (start + 0.4 * (0.65 - start))) < 1e-9);
  assert.equal(m.changes, "Your changes: 40% of the way to clear");
  assert.equal(m.valueText, "Strong, 40% of the way to clear");
});

test("a passage taken under the line reads Clear", () => {
  const m = meterModel({ group: "weak", first_group: "mild", score: 0.7, first_score: 0.92, progress: 1 }, T);
  assert.equal(m.zone, "clear");
  assert.equal(m.label, "Clear");
  assert.equal(m.changes, "Your changes: cleared");
  assert.equal(meterModel({ group: "cleared", first_group: "strong", score: 0.2, first_score: 0.99, progress: 1 }, T).zone, "clear");
});

test("without raw scores or ratios the meter still places the passage, with no Your changes line", () => {
  const m = meterModel({ group: "strong", first_group: "strong", score: 0.97, first_score: 0.97, progress: null, ratio: null }, T);
  assert.equal(m.zone, "strong");
  assert.equal(m.changes, "");
  assert.equal(m.valueText, "Strong");
});

test("the ratio shows once, in words; Details holds the decimals", () => {
  assert.equal(ratioLine({ ratio: 18.2, ratio_floored: false }), "18× more common in AI text than in your writing");
  assert.equal(ratioLine({ ratio: 55, ratio_floored: true }), "over 55× more common in AI text than in your writing");
  assert.equal(ratioLine({ ratio: 3.25 }), "3.3× more common in AI text than in your writing");
  assert.equal(ratioLine({ ratio: null }), "");
  const rows = detailsRows({ id: "P-003", score: 0.95, first_score: 0.97, paragraphs: [] }, T);
  assert.deepEqual(rows.map((r) => r[0]), ["Score now", "Score at the scan", "Flag line", "Strong from", "Passage", "Paragraphs driving it"]);
  assert.deepEqual(rows[0], ["Score now", "0.95"]);
  assert.deepEqual(rows[5], ["Paragraphs driving it", "all of them"]);
  assert.equal(detailsRows({ id: "P-1", score: 0.95, first_score: 0.95, paragraphs: [] }, T).length, 5);
});

// ------------------------------------------------------------------ list badges, compare, showing box, copy

test("ready to replace means a live marked paragraph has rewrites waiting", () => {
  const p = P("a", "strong", [1, 2]);
  assert.equal(readyToReplace(p, { "a-0": { state: "ready", count: 1 } }, new Set()), true);
  assert.equal(readyToReplace(p, { "a-0": { state: "ready", count: 1 } }, new Set(["a-0"])), false);
  assert.equal(readyToReplace(p, { "a-0": { state: "ready", count: 0 } }, new Set()), false);
});

test("each list item says where its rewrites stand", () => {
  const p = P("a", "strong", [1, 2]);
  assert.deepEqual(badgeFor(p, { "a-0": { state: "ready", count: 2 }, "a-1": { state: "pending", ahead: 2 } }, new Set(), false),
    { text: "2 rewrites ready", kind: "ready" });
  assert.equal(badgeFor(p, { "a-0": { state: "ready", count: 1 } }, new Set(), false).text, "1 rewrite ready");
  assert.equal(badgeFor(p, { "a-0": { state: "pending", ahead: 2 }, "a-1": { state: "pending", ahead: 5 } }, new Set(), false).text, "In queue (#3)");
  assert.equal(badgeFor(p, { "a-0": { state: "running" } }, new Set(), false).text, "Writing…");
  assert.equal(badgeFor(p, { "a-0": { state: "on_request" }, "a-1": { state: "on_request" } }, new Set(), true).text, "Ask Claude");
  assert.equal(badgeFor(p, { "a-0": { state: "on_request" }, "a-1": { state: "on_request" } }, new Set(), false).text, "Ask for rewrites");
  assert.equal(badgeFor(p, { "a-0": { state: "unavailable" } }, new Set(), false).text, "Rewriter unavailable");
  assert.equal(badgeFor(p, { "a-0": { state: "ready", count: 0 }, "a-1": { state: "ready", count: 0 } }, new Set(), false).text, "No rewrite: see why");
  assert.equal(badgeFor(p, {}, new Set(["a-0", "a-1"]), false).text, "Dismissed");
  assert.equal(badgeFor({ ...p, decision: "kept" }, {}, new Set(), false).text, "Kept");
  assert.equal(badgeFor({ ...p, decision: "disclosed" }, {}, new Set(), false).text, "Declared AI-assisted");
  assert.equal(badgeFor({ ...p, group: "cleared" }, {}, new Set(), false).text, "Clear");
  const replaced = { ...p, paragraphs: [{ ...p.paragraphs[0], replaced: true }, { ...p.paragraphs[1], key: false }] };
  assert.equal(badgeFor(replaced, {}, new Set(), false).text, "Replaced");
  assert.deepEqual(badgeFor(p, {}, new Set(), false), { text: "", kind: "" });
});

test("a passage whose paragraphs are all unmarked still gets an ask state from its paragraphs", () => {
  const p = { ...P("a", "weak", [1]), paragraphs: [{ hash: "a-0", key: false, word_index: 1 }] };
  assert.equal(badgeFor(p, { "a-0": { state: "on_request" } }, new Set(), false).text, "Ask for rewrites");
});

test("compare with original marks the words that changed", () => {
  assert.deepEqual(wordDiff("the shift came fast", "the shift arrived fast"),
    [{ op: "same", text: "the shift " }, { op: "del", text: "came" }, { op: "add", text: "arrived" }, { op: "same", text: " fast" }]);
  assert.deepEqual(wordDiff("same", "same"), [{ op: "same", text: "same" }]);
  assert.deepEqual(wordDiff("", "new words"), [{ op: "add", text: "new words" }]);
});

test("the showing box names the paragraph and quotes its opening", () => {
  const p = { section: "Chapter 3", paragraphs: [{ hash: "x" }, { hash: "y" }, { hash: "z" }, { hash: "w" }] };
  assert.equal(showingWhere(p, "y"), "Chapter 3 · paragraph 2 of 4 in this passage");
  assert.equal(showingWhere({ paragraphs: [{ hash: "x" }, { hash: "y" }] }, "x"), "paragraph 1 of 2 in this passage");
  assert.equal(showingWhere({ paragraphs: [{ hash: "x" }] }, "x"), "this passage's only paragraph");
  assert.equal(opening("one two three", 7), "one two…");
  assert.equal(opening("short"), "short");
});

test("the chip and the two cards say where rewrites are written", () => {
  assert.equal(rewriterChip({ claude_opt_in: false }), "Rewrites: on this PC");
  assert.equal(rewriterChip({ claude_opt_in: true }), "Rewrites: Claude, text leaves this PC");
  assert.deepEqual(REWRITER_CARDS.local, { title: "On this PC", note: "Private, slow: minutes per paragraph" });
  assert.deepEqual(REWRITER_CARDS.claude, { title: "Claude", note: "Fast; text leaves this PC; paid per use" });
});

test("plain copy: no commands, counts read naturally", () => {
  assert.equal(COPY.tables(1), "1 passage in tables was not checked closely and is not underlined.");
  assert.equal(COPY.tables(3), "3 passages in tables were not checked closely and are not underlined.");
  assert.equal(COPY.dashSummary(31), "31 changes, each to the punctuation its sentence needs.");
  assert.equal(COPY.dashSummary(1), "1 change, to the punctuation its sentence needs.");
  assert.equal(COPY.dashDone(31, 0), "Changed 31. Use Undo in Word to reverse.");
  assert.equal(COPY.dashDone(29, 2), "Changed 29. 2 could not be found (their paragraphs changed); Rescan. Use Undo in Word to reverse.");
  for (const v of Object.values(COPY)) if (typeof v === "string") assert.ok(!/uv run|ollama pull|sources\.yaml|cut-off/.test(v), v);
});

test("Word's theme colour decides dark mode; an unreadable colour leaves it to the system", () => {
  assert.equal(isDarkColour("#262626"), true);
  assert.equal(isDarkColour("#FFFFFF"), false);
  assert.equal(isDarkColour("ffffff"), false);
  assert.equal(isDarkColour(""), null);
  assert.equal(isDarkColour(undefined), null);
});

test("a paragraph typed into since the scan is told apart from a different paragraph", () => {
  const was = "The shift came faster than most of us expected, and the old plans no longer fit.";
  assert.equal(editedVersionOf(was, was), false);
  assert.equal(editedVersionOf(was, was.replace("faster", "sooner")), true);   // same opening
  assert.equal(editedVersionOf(was, "Then " + was.slice(4)), true);            // same ending
  assert.equal(editedVersionOf(was, "A completely different paragraph about something else."), false);
  assert.equal(editedVersionOf(was, ""), false);
});

test("the pinned status is one short line", () => {
  assert.equal(statusLine(3, 3, "3:03 PM"), "3 passages · 3 phrase hints · scanned 3:03 PM");
  assert.equal(statusLine(1, 0, "9:00 AM"), "1 passage · scanned 9:00 AM");
  assert.equal(statusLine(0, 0, "9:00 AM"), "Nothing flagged · scanned 9:00 AM");
});

// ------------------------------------------------------------------ fixes from the whole-branch review

import { navList, canStep, cursorAction, patchState, listFilter } from "../../src/provenance/addin/static/logic.mjs";

test("the passage shown stays in the Next / n-of-N order even when the filter no longer lists it", () => {
  const ps = [P("a", "strong", [1]), P("b", "mild", [2]), P("c", "weak", [3])];
  const states = { "a-0": { state: "ready", count: 1 }, "c-0": { state: "ready", count: 2 } };
  // b was the one shown; its last ready rewrite went in, so Ready to replace drops it
  const list = navList(ps, { filter: "all", readyOnly: true }, states, new Set(), "b");
  assert.deepEqual(list.map((p) => p.id), ["a", "b", "c"]);
  assert.equal(stepIn(list, "b", 1).id, "c");
  assert.equal(positionText(list, "b"), "2 of 3");
  // opened from Word while another tab is chosen
  assert.deepEqual(navList(ps, { filter: "strong" }, {}, new Set(), "c").map((p) => p.id), ["a", "c"]);
  assert.deepEqual(navList(ps, { filter: "strong" }, {}, new Set(), null).map((p) => p.id), ["a"]);
});

test("Next is off while a change is being written", () => {
  const list = [{ id: "a" }, { id: "b" }];
  assert.equal(canStep(list, "a", 1, false), true);
  assert.equal(canStep(list, "a", 1, true), false);
  assert.equal(canStep(list, "b", 1, false), false);
});

test("a cursor move in the hint's own paragraph keeps the phrase view; another flagged paragraph opens it", () => {
  const base = { current: "p1", hintHash: "p2" };
  assert.equal(cursorAction({ ...base, view: "phrase", h: "p2", flagged: true }), "same");
  assert.equal(cursorAction({ ...base, view: "phrase", h: "p3", flagged: true }), "open");
  assert.equal(cursorAction({ ...base, view: "phrase", h: "p4", flagged: false }), "away");
  assert.equal(cursorAction({ ...base, view: "passage", h: "p1", flagged: true }), "same");
  assert.equal(cursorAction({ ...base, view: "passage", h: "p2", flagged: true }), "open");
  assert.equal(cursorAction({ ...base, view: "passage", h: "p9", flagged: false }), "away");
  assert.equal(cursorAction({ ...base, view: "list", h: "p1", flagged: true }), "open");
});

test("a fresh answer for one paragraph updates its list status", () => {
  const states = { x: { state: "ready", count: 2, ahead: 0, refused: false }, y: { state: "pending", count: 0 } };
  const out = patchState(states, "x", { state: "ready", rewrites: [] });
  assert.deepEqual(out.x, { state: "ready", count: 0, ahead: 0, refused: false });
  assert.equal(out.y, states.y);
  assert.deepEqual(patchState({}, "z", { state: "pending", ahead: 3, rewrites: [] }).z, { state: "pending", count: 0, ahead: 3 });
});

test("moveHash carries the list status too", async () => {
  const { moveHash } = await import("../../src/provenance/addin/static/logic.mjs");
  const entry = { para: { hash: "old", text: "a" }, passage: {} };
  const S = { byHash: new Map([["old", entry]]), annIds: new Map(), hashByAnn: new Map(), sugg: new Map(), fetched: new Set(),
    dismissed: new Set(), states: { old: { state: "ready", count: 1 } }, current: null };
  moveHash(S, "old", "new", "b");
  assert.deepEqual(S.states, { new: { state: "ready", count: 1 } });
});

test("with nothing to filter, the list goes back to All so it can say Nothing flagged", () => {
  assert.equal(listFilter("phrases", 0, 0), "all");
  assert.equal(listFilter("strong", 0, 0), "all");
  assert.equal(listFilter("phrases", 0, 2), "phrases");
  assert.equal(listFilter("mild", 3, 0), "mild");
});

// ---------------------------------------------------------------- the passage as it is in Word now

test("the passage now is found by the paragraphs left unchanged, and not when one was added or removed inside it", () => {
  const passage = { paragraphs: [{ hash: "a", text: "one two three four", word_index: 0, pos: 0 },
    { hash: "b", text: "five six seven eight", word_index: 1, pos: 1 }, { hash: "c", text: "nine ten eleven twelve", word_index: 2, pos: 2 }] };
  const t = (...h) => h.map(() => "x");
  assert.deepEqual(passageNowIndexes(passage, ["z", "a", "B", "c"], t(1, 2, 3, 4)), { 0: 1, 1: 2, 2: 3 });  // b edited, one added above
  assert.equal(passageNowIndexes(passage, ["a", "b", "new", "c"], t(1, 2, 3, 4)), null);                  // one added inside
});

test("an edited paragraph at the passage's edge, or in a passage with none unchanged, must still look like itself", () => {
  const passage = { paragraphs: [{ hash: "a", text: "The gate was rusted shut when we arrived that spring.", word_index: 3, pos: 0 },
    { hash: "b", text: "Nobody had the key, so we climbed over it in the rain.", word_index: 4, pos: 2 }] };
  const edited = "Nobody had the key, so we climbed over it, soaked.";
  assert.deepEqual(passageNowIndexes(passage, ["x", "y", "z", "a", "B"], ["", "", "", passage.paragraphs[0].text, edited]), { 0: 3, 2: 4 });
  // b was removed: what now follows a is something else, so nothing is guessed
  assert.equal(passageNowIndexes(passage, ["x", "y", "z", "a", "h"], ["", "", "", passage.paragraphs[0].text, "Chapter Two"]), null);
  const both = [passage.paragraphs[0].text.replace("spring", "April"), edited];
  assert.deepEqual(passageNowIndexes(passage, ["x", "y", "z", "A", "B"], ["", "", "", ...both]), { 0: 3, 2: 4 });
  assert.equal(passageNowIndexes(passage, ["x", "y"], ["Something else entirely.", "And more of it."]), null);
});

test("after a passage is scanned again, the pane says which zone it is in now", () => {
  assert.equal(rescanText("Mild"), "Scanned this passage again: it is now Mild.");
});

test("a passage's phrase hints are replaced, and the others keep their marks, dismissals and jobs", () => {
  const S = { phrases: [{ word_index: 0, start: 0, id: "a" }, { word_index: 2, start: 4, id: "old1" }, { word_index: 2, start: 9, id: "old2" },
    { word_index: 5, start: 1, id: "z" }], phraseDismissed: new Set([1, 3]), phraseDone: new Set([3]), contextJobs: new Map([[2, "gone"], [3, "kept"]]) };
  replaceHints(S, new Set([2]), [{ word_index: 2, start: 2, id: "new" }]);
  assert.deepEqual(S.phrases.map((h) => h.id), ["a", "new", "z"]);
  assert.deepEqual([...S.phraseDismissed], [2]);
  assert.deepEqual([...S.phraseDone], [2]);
  assert.deepEqual([...S.contextJobs], [[2, "kept"]]);
});

test("a first or last paragraph rewritten by hand is still found when the text around the passage has not moved", () => {
  const paras = [{ hash: "a", text: "one two three four", word_index: 1, pos: 0 }, { hash: "b", text: "five six seven eight", word_index: 2, pos: 1 }];
  const scanned = ["A title", paras[0].text, paras[1].text, "A closing line"];
  const mine = "Entirely different words of my own";
  const passage = { paragraphs: paras };
  assert.deepEqual(passageNowIndexes(passage, ["t", "x", "b", "c"], ["A title", mine, paras[1].text, "A closing line"], scanned), { 0: 1, 1: 2 });
  assert.deepEqual(passageNowIndexes(passage, ["t", "a", "x", "c"], ["A title", paras[0].text, mine, "A closing line"], scanned), { 0: 1, 1: 2 });
  // a one-paragraph passage, rewritten: both of its neighbours are where they were
  const one = { paragraphs: [paras[0]] };
  assert.deepEqual(passageNowIndexes(one, ["t", "x", "c"], ["A title", mine, "A closing line"], ["A title", paras[0].text, "A closing line"]), { 0: 1 });
  // at the end of the document there is no paragraph after
  assert.deepEqual(passageNowIndexes(passage, ["t", "a", "x"], ["A title", paras[0].text, mine], scanned.slice(0, 3)), { 0: 1, 1: 2 });
  // never when the neighbour changed too, or when what is now there is only a blank line left by a deleted paragraph
  assert.equal(passageNowIndexes(passage, ["z", "x", "b", "c"], ["Another title", mine, paras[1].text, "A closing line"], scanned), null);
  const gap = { paragraphs: paras.map((x) => ({ ...x, word_index: x.word_index + 1 })) };
  assert.equal(passageNowIndexes(gap, ["i", "", "b", "c"], ["Intro", "", paras[1].text, "A closing line"], ["Intro", "", paras[0].text, paras[1].text, "A closing line"]), null);
  // a blank line beside it proves nothing by itself: deleting the last paragraph with its blank line must not
  // take the next one for it
  const spaced = ["A title", paras[0].text, paras[1].text, "", "The next section", "", "Its text"];
  const after = ["A title", paras[0].text, "The next section", "", "Its text"];
  assert.equal(passageNowIndexes(passage, ["t", "a", "n", "", "m"], after, spaced), null);
  // with the same text beyond the blank line, a rewrite is still found
  const kept = ["A title", paras[0].text, mine, "", "The next section", "", "Its text"];
  assert.deepEqual(passageNowIndexes(passage, ["t", "a", "x", "", "n", "", "m"], kept, spaced), { 0: 1, 1: 2 });
});

test("a card is redrawn when the rewriter changes, so its button says where the text goes", () => {
  const s = { state: "on_request", rewrites: [], sends_text: false };
  assert.notEqual(cardKey(s), cardKey({ ...s, sends_text: true }));
});

// ---------------------------------------------------------------- rewrites for this passage

const OFFER = { paragraphs: [{ pos: 1 }, { pos: 3 }, { pos: 4 }], score: 0.41, reaches: "line", toward: 1 };

test("a passage offer says how many paragraphs it replaces and where that takes the passage", () => {
  assert.equal(offerLine(OFFER, 6), "Replace 3 of 6 paragraphs → under the line");
  assert.equal(offerLine({ ...OFFER, reaches: "clear" }, 6), "Replace 3 of 6 paragraphs → Clear");
  const all = { paragraphs: [{}, {}, {}, {}, {}, {}], reaches: null, toward: 0.58 };
  assert.equal(offerLine(all, 6), "Replace 6 of 6 paragraphs → 58% of the way to clear");
  assert.equal(offerLine(all, 6, true), "Replace all 6 paragraphs → 58% of the way to clear");
  assert.equal(offerLine({ ...all, toward: null }, 6), "Replace 6 of 6 paragraphs → a lower score");
  assert.equal(offerDetail(OFFER, 0.67), "¶2, ¶4, ¶5 · 0.67 → 0.41");
  assert.equal(offerDetail(OFFER, 0.67, (pos) => pos), "¶1, ¶3, ¶4 · 0.67 → 0.41");
  assert.equal(replaceSetLabel(3), "Replace these 3");
  assert.equal(replaceSetLabel(1), "Replace this paragraph");
});

test("asking for a passage names the paragraphs still to write, the time, and what would leave this PC", () => {
  const pr = { written: 0, total: 6, to_write: ["a", "b", "c", "d", "e", "f"], seconds_per_paragraph: 160, whole_seconds: 960, sends_text: false, combo: null };
  assert.deepEqual(passageAsk(pr), { label: "Rewrite paragraph by paragraph", note: "6 paragraphs · about 16 min on this PC" });
  assert.deepEqual(passageAsk({ ...pr, written: 3, to_write: ["d", "e", "f"] }), { label: "Rewrite the other 3 one by one", note: "3 of 6 are already written · about 8 min on this PC" });
  assert.deepEqual(passageAsk({ ...pr, seconds_per_paragraph: null }), { label: "Rewrite paragraph by paragraph", note: "6 paragraphs · a few minutes each on this PC" });
  assert.deepEqual(passageAsk({ ...pr, sends_text: true }), { label: "Rewrite paragraph by paragraph", note: "Sends these 6 paragraphs to Anthropic; they leave this PC." });
  assert.deepEqual(passageAsk({ ...pr, sends_text: true, to_write: ["a"] }), { label: "Rewrite the other paragraph", note: "5 of 6 are already written. Sends this paragraph to Anthropic; it leaves this PC." });
  assert.deepEqual(passageAsk({ ...pr, written: 5, to_write: ["f"] }), { label: "Rewrite the other paragraph", note: "5 of 6 are already written · about 3 min on this PC" });
  assert.equal(passageAsk({ ...pr, written: 5, to_write: ["f"], seconds_per_paragraph: null }).note, "5 of 6 are already written · a few minutes on this PC");
  assert.deepEqual(wholeAsk(pr, 6), { label: "Rewrite all 6 together", note: "about 16 min on this PC", primary: false });
  assert.equal(wholeAsk({ ...pr, whole_seconds: null }, 6).note, "a few minutes a paragraph on this PC");
  assert.equal(wholeAsk({ ...pr, sends_text: true }, 6).note, "Sends these 6 paragraphs to Anthropic; they leave this PC.");
  assert.equal(wholeAsk({ ...pr, written: 6, to_write: [] }, 6).primary, true);
  assert.equal(wholeAsk({ ...pr, written: 6, to_write: [], combo: OFFER }, 6).primary, false);
  assert.equal(noComboText(), "Even together, the drafts for these paragraphs do not lower the passage enough. Rewriting the whole passage in one go may.");
});

test("the passage's wait shows paragraphs written, time elapsed and time left", () => {
  const busy = { state: "running", ahead: 0, running_for: 10, left: 400, elapsed: 95 };
  assert.deepEqual(passageWait(busy, 3, 6, 5), { head: "Writing rewrites for this passage", detail: "3 of 6 paragraphs written so far · 1:40 elapsed · about 7 min left", percent: 50 });
  assert.equal(passageWait({ ...busy, state: "pending", ahead: 2 }, 0, 6).head, "Waiting its turn: 2 paragraphs ahead");
  assert.equal(passageWait({ ...busy, state: "pending", elapsed: null, left: null }, 0, 6).detail, "0 of 6 paragraphs written so far · usually a few minutes a paragraph on this PC");
  assert.equal(passageWait({ ...busy, elapsed: null, left: null }, 0, 6, 0, true).detail, "0 of 6 paragraphs written so far · Claude usually takes under a minute a paragraph");
  assert.equal(waitingProgress({ state: "running", running_for: 5, left: 100, seconds_per_paragraph: 50 }, 0, "Rewriting the whole passage in one go").head, "Rewriting the whole passage in one go");
});

test("a paragraph with no rewrite of its own points to the passage's section", () => {
  const passage = { score: 0.67, paragraphs: [{}, {}, {}] };
  assert.ok(noRewriteText(passage, [], true).endsWith("so changing it alone moves the score little. Try Whole passage, or edit it yourself."));
  assert.ok(noRewriteText(passage).endsWith("so changing it alone moves the score little."));
  assert.ok(!noRewriteText({ score: 0.67, paragraphs: [{}] }, [], true).includes("Whole passage"));
});

// ---------------------------------------------------------------- Create rewrites for all

test("the list header offers to create rewrites for all with the count and the time", () => {
  assert.equal(createAllLabel(212, 160), "Create rewrites for all: 212 paragraphs, about 9 h 25 min on this PC");
  assert.equal(createAllLabel(212, null), "Create rewrites for all: 212 paragraphs, a few minutes each on this PC");
  assert.equal(createAllLabel(1, 160), "Create rewrites for all: 1 paragraph, about 3 min on this PC");
  assert.equal(resumeLabel(175, 160), "Resume: 175 paragraphs, about 7 h 47 min on this PC");
});

test("a run says where it is, and offers Stop or Resume", () => {
  const run = { state: "running", done: 37, total: 212, reason: "", elapsed: 3700, left: 28000 };
  assert.deepEqual(runLine(run), { head: "Creating rewrites for all – 37 of 212 paragraphs", detail: "about 7 h 47 min left · 1:01:40 elapsed", action: "stop" });
  assert.equal(runLine({ ...run, left: null }).detail, "time left shows once a paragraph has been timed · 1:01:40 elapsed");
  assert.deepEqual(runLine({ ...run, state: "paused", reason: "It isn't running." }), { head: "Rewriting stopped after 37 of 212 paragraphs", detail: "It isn't running.", action: "resume" });
  assert.deepEqual(runLine({ ...run, state: "stopped" }), { head: "Rewriting stopped after 37 of 212 paragraphs", detail: "You stopped it.", action: "resume" });
  assert.equal(runLine({ ...run, state: "idle" }), null);
  assert.equal(runLine({ ...run, state: "done" }), null);
});

test("a passage rewrite shows on the list and counts under Ready to replace", () => {
  const p = { id: "P1", group: "mild", first_group: "mild", paragraphs: [{ hash: "a", word_index: 0 }, { hash: "b", word_index: 1 }] };
  const states = { a: { state: "ready", count: 0 }, b: { state: "ready", count: 0 } };
  const ready = { P1: "ready" };
  assert.deepEqual(badgeFor(p, states), { text: "No rewrite: see why", kind: "none" });
  assert.deepEqual(badgeFor(p, states, new Set(), false, ready), { text: "Rewrite for the passage ready", kind: "ready" });
  assert.equal(badgeFor(p, { ...states, a: { state: "ready", count: 2 } }, new Set(), false, ready).text, "2 rewrites ready");
  assert.equal(badgeFor(p, { ...states, a: { state: "running" } }, new Set(), false, ready).text, "Rewrite for the passage ready");
  assert.equal(badgeFor({ ...p, decision: "kept" }, states, new Set(), false, ready).text, "Kept");
  assert.equal(readyToReplace(p, states, new Set()), false);
  assert.equal(readyToReplace(p, states, new Set(), ready), true);
  assert.equal(visiblePassages([p], { readyOnly: true }, states, new Set(), ready).length, 1);
  assert.equal(navList([p], { readyOnly: true }, states, new Set(), null, ready).length, 1);
});

import { durationText, finalSteps, liveSteps, stepTimesText } from "../../src/provenance/addin/static/logic.mjs";

test("a step's duration reads in seconds, minutes or hours", () => {
  assert.equal(durationText(0.4), "under 1 sec");
  assert.equal(durationText(45), "45 sec");
  assert.equal(durationText(59.6), "1 min");
  assert.equal(durationText(125), "2 min");
  assert.equal(durationText(1920), "32 min");
  assert.equal(durationText(3900), "1 h 5 min");
});

test("the finished steps are listed beside the Scan button", () => {
  assert.deepEqual(stepTimesText([]), []);
  assert.deepEqual(stepTimesText([120, 1920, 840]), ["Step 1: 2 min", "Step 2: 32 min", "Step 3: 14 min"]);
});

test("a step's time appears as soon as the scan has moved past it", () => {
  assert.deepEqual(liveSteps({ phase: "scoring", elapsed: 50 }, 60, true), []);
  // 200 s since Scan was pressed, 80 of them analyzing: step 1 took 120
  assert.deepEqual(liveSteps({ phase: "pinpointing", phase_elapsed: 80 }, 200, true), [120]);
  assert.deepEqual(liveSteps({ phase: "finishing", phase_elapsed: 30, analyzing: 80 }, 230, true), [120, 80]);
  // a later scan has two steps, so analyzing is not over until the underlines are
  assert.deepEqual(liveSteps({ phase: "finishing", phase_elapsed: 30, analyzing: 80 }, 230, false), [120]);
  // an older service still running says neither: nothing is shown rather than a wrong figure
  assert.deepEqual(liveSteps({ phase: "finishing", phase_elapsed: 30 }, 230, true), []);
});

test("the final times come from the service's own timing and the underlining", () => {
  const timings = { analyzing: 80, loading: 30 };
  assert.deepEqual(finalSteps(230, 12, timings, true), [120, 80, 42]);
  assert.deepEqual(finalSteps(230, 12, timings, false), [120, 122]);
  assert.deepEqual(finalSteps(230, 12, undefined, true), []);
});

test("a waiting paragraph or passage offers to be moved to next in line, saying how long that would take", () => {
  assert.equal(waitingProgress({ state: "pending", ahead: 18, left: 4260, move: { left: 480 } }).move, "Move to next in line (wait about 8 min)");
  assert.equal(waitingProgress({ state: "pending", ahead: 3, left: null, move: { left: null } }).move, "Move to next in line");
  assert.equal(waitingProgress({ state: "pending", ahead: 0, left: 50, move: null }).move, undefined);
  assert.equal(passageWait({ state: "pending", ahead: 2, move: { left: 30 } }, 0, 3).move, "Move to next in line (wait under a minute)");
  assert.equal(passageWait({ state: "running", ahead: 0, move: { left: 600 } }, 1, 3).move, "Move to next in line (wait about 10 min)");
});

test("an action on an unsaved document, or on a scan made before it was saved, says what to do", () => {
  assert.equal(saveProblem("", "", "Save first."), "Save first.");
  assert.match(saveProblem("C:\a.docx", "", "Save first."), /Scan again/);
  assert.equal(saveProblem("C:\a.docx", "C:\a.docx", "Save first."), null);
});

test("a Word error names the call that failed", () => {
  assert.equal(errorText({ message: "GeneralException", debugInfo: { errorLocation: "Paragraph.insertText" } }), "GeneralException (Word step: Paragraph.insertText)");
  assert.equal(errorText({ message: "Rescan." }), "Rescan.");
});

test("waiting for a passage's rewrites counts the seconds, and a failure says so", () => {
  assert.equal(passageLoading(0.4, ""), "Checking for rewrites of this passage…");
  assert.equal(passageLoading(12.6, ""), "Checking for rewrites of this passage… 12 s so far");
  assert.equal(passageLoading(12, "The service stopped."), "Could not get this passage's rewrites: The service stopped. Trying again every 5 seconds.");
});

test("each tab says what is waiting behind it", () => {
  assert.equal(paragraphNote(undefined), "");
  assert.equal(paragraphNote({ state: "running" }), "writing…");
  assert.equal(paragraphNote({ state: "ready", rewrites: [{}, {}] }), "2 ready");
  assert.equal(paragraphNote({ state: "ready", rewrites: [] }), "none found");
  assert.equal(paragraphNote({ state: "on_request" }), "not written");
  assert.equal(passageNote(undefined), "checking…");
  assert.equal(passageNote({ combo: {}, total: 8, written: 8 }), "ready");
  assert.equal(passageNote({ busy: {}, total: 8, written: 3 }), "3 of 8");
  assert.equal(passageNote({ total: 8, written: 8, whole: { state: "ready" } }), "none found");
  assert.equal(passageNote({ total: 8, written: 0 }), "");
});

test("a replacement says which step it is on and for how long", () => {
  assert.equal(replaceStep("Checking the passage", 0.2), "Checking the passage…");
  assert.equal(replaceStep("Scoring the passage again", 41.9), "Scoring the passage again… 41 s so far");
});

test("a one-go rewrite that gave nothing says so, on the button and the tab", () => {
  const pr = { total: 8, written: 2, to_write: ["a"], whole: { state: "ready", reason: "No gain." } };
  assert.equal(wholeAsk(pr, 8).label, "Try all 8 together again");
  assert.equal(passageNote(pr), "no gain");
  assert.equal(wholeResult(pr.whole), "Finished: nothing to show, and your text is unchanged. No gain.");
  assert.equal(wholeResult({ state: "unavailable", reason: "Claude refused." }), "Claude refused.");
});

test("the Why line gives every reason but the parentheses one", () => {
  assert.equal(whyLine(["few or no parentheses, as in AI text", "limited word variety", "the wording is unusually predictable"]),
    "limited word variety; the wording is unusually predictable");
  assert.equal(whyLine(["unusual paren rate"]), "");
  assert.equal(whyLine(undefined), "");
});

// ------------------------------------------------------------------ the nine kinds of check

const PS = (group, first, paras, extra = {}) => ({ id: "x", group, first_group: first, reasons: [], paragraphs: paras, ...extra });
const para = (hash, extra = {}) => ({ hash, key: true, ...extra });

test("hints are counted by kind: found, fixed, kept, and gone with a rewrite", () => {
  const phrases = [{ kind: "symbols" }, { kind: "symbols" }, { kind: "symbols" }, { kind: "symbols" }, { kind: "words" }, {}];
  const c = typeCounts({ phrases, done: new Set([0]), dismissed: new Set([1]), gone: new Set([2]), passages: [], states: {}, passageStates: {},
    dismissedParas: new Set(), tables: [], short: [] });
  assert.deepEqual(c.symbols, { found: 4, fixed: 1, kept: 1, gone: 1, left: 1, working: 0, ready: 0 });
  assert.equal(c.words.left, 1);
  assert.equal(c.phrases.left, 1);  // a hint with no kind from an older service counts as a phrase
});

test("paragraphs and passages are counted from the scan, the answers and the author's choices", () => {
  const passages = [
    PS("strong", "strong", [para("a"), para("b", { replaced: true }), para("c"), para("d", { key: false })]),
    PS("cleared", "mild", [para("e")]),
    PS("mild", "mild", [para("f")], { decision: "kept" }),
  ];
  const c = typeCounts({ phrases: [], done: new Set(), dismissed: new Set(), gone: new Set(), passages,
    states: { a: { state: "running" }, c: { state: "ready", count: 2 } }, passageStates: {}, dismissedParas: new Set(["c"]), tables: [], short: [] });
  assert.deepEqual(c.paragraphs, { found: 5, fixed: 1, kept: 2, gone: 1, left: 1, working: 1, ready: 0 });
  assert.deepEqual(c.passages, { found: 3, fixed: 1, kept: 1, gone: 0, left: 1, working: 1, ready: 0 });
});

test("rhythm counts the passages that carry a rhythm or variety reason; tables and short windows are only counted", () => {
  const passages = [PS("strong", "strong", [para("a")], { reasons: ["limited word variety"] }), PS("mild", "mild", [para("b")], { reasons: ["stock phrasing"] })];
  const c = typeCounts({ phrases: [], done: new Set(), dismissed: new Set(), gone: new Set(), passages, states: {}, passageStates: {},
    dismissedParas: new Set(), tables: [{}, {}], short: [{}] });
  assert.equal(c.rhythm.found, 1);
  assert.deepEqual([c.tables.found, c.tables.left, c.short.found], [2, 2, 1]);
});

test("a cell says what is left, what was done, and what is working", () => {
  assert.deepEqual(typeCell("words", { found: 4, fixed: 1, kept: 1, gone: 0, left: 2, working: 0, ready: 0 }),
    { label: "Words", main: "2 left", sub: "4 found · 1 fixed · 1 kept", state: "open" });
  assert.equal(typeCell("words", { found: 4, fixed: 3, kept: 1, gone: 0, left: 0, working: 0, ready: 0 }).main, "✓ all dealt with");
  assert.equal(typeCell("words", { found: 0, fixed: 0, kept: 0, gone: 0, left: 0, working: 0, ready: 0 }).main, "none found");
  const p = typeCell("paragraphs", { found: 8, fixed: 0, kept: 0, gone: 0, left: 8, working: 3, ready: 2 }, { edited: true });
  assert.equal(p.sub, "8 found · 3 writing · 2 ready · may refresh after your edits");
  assert.equal(typeCell("symbols", { found: 3, fixed: 0, kept: 0, gone: 1, left: 2, working: 0, ready: 0 }).sub, "3 found · 1 cleared by a rewrite");
  assert.equal(typeCell("tables", { found: 2, left: 2 }).main, "2 not checked closely");
  assert.equal(typeCell("symbols", { found: 4, fixed: 0, kept: 0, gone: 0, left: 4, working: 0, ready: 0 }).label, "Symbols and formatting");
});

test("start here is the first of the six checks, easiest first, that still has something left", () => {
  const none = { found: 0, left: 0 };
  assert.equal(startHere({ symbols: none, words: { found: 2, left: 0 }, phrases: { found: 3, left: 2 }, patterns: none, paragraphs: { found: 5, left: 5 }, passages: none }), "phrases");
  assert.equal(startHere({ symbols: none, words: none, phrases: none, patterns: none, paragraphs: none, passages: none }), null);
});

test("hints inside a paragraph a rewrite replaced are gone when the rewrite no longer has the words", () => {
  const oldText = "The robust plan. It is \u2014 fine";
  const phrases = [
    { hash: "h1", start: 4, length: 6 },    // robust: not in the rewrite
    { hash: "h1", start: 22, length: 3 },   // " \u2014 ": not in the rewrite
    { hash: "h2", start: 0, length: 3 },    // another paragraph
    { hash: "h1", start: 0, length: 3 },    // "The": still in the rewrite
    { hash: "h1", start: 4, length: 6 },    // already changed by the author
  ];
  assert.deepEqual(clearedHits(phrases, "h1", oldText, "The plan holds, it is fine", new Set([4])), [0, 1]);
});

test("only the selected kind of check is underlined in the document", () => {
  const rhythm = PS("strong", "strong", [], { reasons: ["limited word variety"] }), plain = PS("mild", "mild", []);
  assert.deepEqual([passageMarked("paragraphs", "all", plain), passageMarked("paragraphs", "strong", plain)], [true, true]);
  assert.deepEqual([passageMarked("passages", "strong", rhythm), passageMarked("passages", "strong", plain)], [true, false]);
  assert.deepEqual([passageMarked("rhythm", "all", rhythm), passageMarked("rhythm", "all", plain)], [true, false]);
  assert.deepEqual(["symbols", "words", "tables", "short"].map((t) => passageMarked(t, "all", rhythm)), [false, false, false, false]);
  assert.equal(hasRhythmReason(rhythm), true);
});

test("a paragraph in the list wears the state of its rewrites", () => {
  assert.deepEqual(paraBadge({ state: "ready", count: 2 }, false), { text: "2 rewrites ready", kind: "ready" });
  assert.deepEqual(paraBadge({ state: "ready", count: 0 }, false), { text: "No rewrite: see why", kind: "none" });
  assert.deepEqual(paraBadge({ state: "running" }, false), { text: "Writing…", kind: "busy" });
  assert.deepEqual(paraBadge({ state: "pending", ahead: 2 }, false), { text: "In queue (#3)", kind: "queue" });
  assert.deepEqual(paraBadge({ state: "on_request" }, true), { text: "Ask Claude", kind: "ask" });
  assert.deepEqual(paraBadge(undefined, false), { text: "", kind: "" });
});
