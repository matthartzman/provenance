// Pure helpers for the task pane (no Office.js here, so node --test can check them).

// The same pane runs on the check page, over a Markdown file: there, what it says about Word is said about the page.
const PAGE_WORDING = [
  [/\b([Uu])se Undo in Word\b/g, "$1se Undo last change"],
  [/\bShowing in Word\b/g, "Showing on the page"],
  [/\bclose Word\b/g, "close this page"],
  [/\breopen the document\b/g, "open the file again"],
  [/\bin Word\b/g, "on the page"],
  [/\b([Tt]he|[Tt]his)( whole)? document\b/g, "$1$2 file"],
  [/\bWord's\b/g, "the page's"],
  [/\bWord\b/g, "the page"],
];

/** ``text`` as the pane should say it where it is running. */
export function say(text, page = !!globalThis.PROVENANCE_PAGE) {
  return page ? PAGE_WORDING.reduce((t, [from, to]) => t.replace(from, to), String(text)) : text;
}

export const TOO_SHORT = "Too short to check: a page needs about 150 words of text.";

export function wordText(text) {
  // Word reports soft line breaks as \v and may include \r; the service reads them as line breaks.
  return String(text ?? "").replace(/\r\n?|\v/g, "\n");
}

export function normalise(text) {
  // Same as provenance.segment.normalise: collapse spaces, tabs and non-breaking spaces; trim each line.
  const t = wordText(text).replace(/[ \t\u00a0\u2009\u202f]+/g, " ");
  return t.split("\n").map((l) => l.trim()).join("\n").trim();
}

export async function paraHash(text) {
  // Same as provenance.addin.core.para_hash: first 16 hex digits of SHA-1 of the normalised text.
  const data = new TextEncoder().encode(normalise(text));
  const digest = await globalThis.crypto.subtle.digest("SHA-1", data);
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("").slice(0, 16);
}

export function joinSlices(slices) {
  const total = slices.reduce((n, s) => n + s.length, 0);
  const out = new Uint8Array(total);
  let at = 0;
  for (const s of slices) { out.set(s, at); at += s.length; }
  return out;
}

export function toBase64(bytes) {
  let bin = "";
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) bin += String.fromCharCode(...bytes.subarray(i, i + step));
  return btoa(bin);
}

export function groupCounts(passages, tables = []) {
  const c = { strong: 0, mild: 0, weak: 0, tables: tables.length };
  for (const p of passages) if (p.group in c) c[p.group] += 1;
  return c;
}

function times(r) {
  return r >= 10 ? r.toFixed(0) : String(Number(r.toFixed(1)));
}

/** The × ratio, shown once in a passage's header; "" for an old calibration without one. */
export function ratioLine(p) {
  if (p.ratio == null) return "";
  return `${p.ratio_floored ? "over " : ""}${times(p.ratio)}× more common in AI text than in your writing`;
}

const pct = (x) => `${Math.max(1, Math.round(100 * x))}%`;

// "Clear" means under the flag line: the threshold of the chosen sensitivity.
export function rewriteLabel(rewrite) {
  if (rewrite.clears) return "gets the passage to clear";
  if (rewrite.toward != null) return `moves the passage ${pct(rewrite.toward)} of the way to clear`;  // judged on the raw score
  return "lowers the passage's score";
}

export const GROUP_TITLE = { strong: "Strong", mild: "Mild", weak: "Weak" };
export const CARD_TITLE = { strong: "Card.Strong", mild: "Card.Mild", weak: "Card.Weak" };
const COLOURS = { strong: "Red", mild: "Berry", weak: "Lavender" };

export function colourFor(group) {
  return COLOURS[group] ?? "Lavender";
}

export function replaceAllowed(info) {
  if (info.currentHash !== info.scannedHash) {
    return { ok: false, why: "This paragraph changed since the scan; Rescan." };
  }
  const kinds = [
    ["footnotes", "a footnote", "footnotes"], ["endnotes", "an endnote", "endnotes"], ["comments", "a comment", "comments"],
    ["fields", "a field or citation", "fields or citations"], ["hyperlinks", "a link", "links"],
    ["contentControls", "a content control", "content controls"], ["revisions", "a tracked change", "tracked changes"],
  ];
  // -1 means Word could not check (an older Word, or the check failed): never assume there is nothing to lose
  const unknown = kinds.filter(([k]) => (info[k] ?? -1) < 0).map(([, , plural]) => plural);
  if (unknown.length) {
    return { ok: false, why: `Word could not check for ${unknown.join(", ")} in this paragraph: edit this one by hand.` };
  }
  const blockers = kinds.filter(([k]) => info[k] > 0).map(([, label]) => label);
  if (blockers.length) {
    return { ok: false, why: `It holds ${blockers.join(", ")}, which Replace would delete: edit this one by hand.` };
  }
  return { ok: true, why: "" };
}

export function nearestIndex(hashes, want, start) {
  // The copy of a paragraph nearest to where the scan found it, so a repeated paragraph is not taken for another.
  let best = -1;
  for (let i = 0; i < hashes.length; i++) {
    if (hashes[i] === want && (best < 0 || Math.abs(i - start) < Math.abs(best - start))) best = i;
  }
  return best;
}

/**
 * Where each paragraph of a passage is in Word now: {pos: word index}, or null when paragraphs were added or removed
 * inside it. ``hashes`` and ``texts`` are the document's paragraphs now. Paragraphs still unchanged show how far the
 * passage has moved, and they must all agree. An edited one between two unchanged ones is in its place; any other is
 * taken if what is there still reads like it, or if it is bounded by unchanged text on both sides: ``scanned`` (the
 * document's paragraphs at the scan) says what stood just outside the passage. So another paragraph is never taken
 * for it.
 */
export function passageNowIndexes(passage, hashes, texts, scanned = null) {
  const paras = passage.paragraphs;
  const found = paras.map((x) => nearestIndex(hashes, x.hash, x.word_index));
  const shifts = new Set(paras.map((x, i) => (found[i] < 0 ? null : found[i] - x.word_index)).filter((s) => s !== null));
  if (shifts.size > 1) return null;
  const shift = shifts.size ? [...shifts][0] : 0;
  const anchored = found.map((i, k) => (i >= 0 ? k : -1)).filter((k) => k >= 0);
  // the text just outside the passage is where it was, read out to the first line that is not blank, or the
  // document still ends there
  const held = (x, side) => {
    if (!scanned) return false;
    for (let was = x.word_index + side; ; was += side) {
      const now = was + shift;
      if (was < 0 || was >= scanned.length) return now < 0 || now >= texts.length;
      if (now < 0 || now >= texts.length || normalise(texts[now]) !== normalise(scanned[was])) return false;
      if (normalise(scanned[was]) !== "") return true;
    }
  };
  const out = {};
  for (const [k, x] of paras.entries()) {
    const at = x.word_index + shift;
    if (found[k] < 0) {
      const before = anchored.length && k > anchored[0], after = anchored.length && k < anchored[anchored.length - 1];
      const bounded = (before || held(paras[0], -1)) && (after || held(paras[paras.length - 1], 1));
      const inPlace = (before && after) || editedVersionOf(x.text, texts[at]) || (bounded && normalise(texts[at]) !== "");
      if (!(at >= 0 && at < hashes.length && inPlace)) return null;
    }
    out[x.pos] = at;
  }
  return out;
}

export const MAX_UPLOAD_BYTES = 75 * 1024 * 1024;  // the service takes 100 MB of request; base64 adds a third

export function uploadTooLarge(bytes) {
  return bytes > MAX_UPLOAD_BYTES;
}

// ------------------------------------------------------------------ timers

export function scanEstimate(p) {
  // From the 300-word stretches scored so far; the rest of a scan (reading, matching) is quick.
  if (p.phase === "finishing" || p.phase === "done") return { percent: 100, remaining: null };
  if (!p.total || !p.done) return { percent: 0, remaining: null };
  const spent = p.phase === "pinpointing" ? p.phase_elapsed : p.elapsed;  // each phase has its own pace
  return { percent: Math.round((100 * p.done) / p.total), remaining: Math.round((spent / p.done) * (p.total - p.done)) };
}

export function rewriteEstimate(p) {
  if (!p.total) return null;
  const per = p.seconds_per_paragraph;
  if (p.ready >= p.total) return { percent: 100, remaining: 0 };
  if (!per) return { percent: Math.round((100 * p.ready) / p.total), remaining: null };
  const inHand = p.running_for == null ? 0 : Math.min(p.running_for, 0.95 * per);  // a slow paragraph is never "done" early
  return { percent: Math.round((100 * (p.ready + inHand / per)) / p.total), remaining: Math.round((p.total - p.ready) * per - inHand) };
}

export function clockText(seconds) {
  const s = Math.max(0, Math.round(seconds || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${r}` : `${m}:${r}`;
}

export function leftText(seconds) {
  if (seconds == null) return "estimating time left…";
  if (seconds < 60) return "under a minute left";
  const mins = Math.round(seconds / 60);
  return mins < 60 ? `about ${mins} min left` : `about ${Math.floor(mins / 60)} h ${mins % 60} min left`;
}

export function timerText(label, est, elapsed) {
  return `${label}: ${est.percent}% · ${clockText(elapsed)} elapsed · ${leftText(est.remaining)}`;
}

// ------------------------------------------------------------------ which paragraphs drive a passage

export function pinpointSummary(passage) {
  const n = passage.paragraphs.length;
  if (n < 2) return "";
  if (passage.spread) return `spread evenly over ${n} paragraphs`;
  return `${passage.paragraphs.filter((x) => x.key).length} of ${n} paragraphs drive the score`;
}

export function pinpointText(para, passage) {
  if (passage.spread) return "No single paragraph stands out: the whole passage reads this way.";
  if (para.drop == null) return "";
  if (para.toward == null) return para.key ? "It is one of the paragraphs driving the score." : "It adds little to the score: rewrite the marked paragraphs first.";
  return para.key
    ? `Leaving this paragraph out would move the passage ${pct(para.toward)} of the way to clear: it is one of the paragraphs driving the score.`
    : `Leaving this paragraph out would move the passage only ${pct(para.toward)} of the way to clear: rewrite the marked paragraphs first.`;
}

// The rewrite queue's progress: a bold head, the detail, and what the author can do meanwhile.
export function rewriteProgress(p) {
  if (!p.total) return null;
  if (p.ready >= p.total) {
    return { head: "", detail: `Suggested rewrites ready for all ${p.total} paragraphs${p.elapsed != null ? ` (took ${clockText(p.elapsed)}, ${p.rewriter})` : ` (${p.rewriter})`}.`, hint: "", done: true };
  }
  const head = `Writing suggested rewrites – ${p.ready} of ${p.total} paragraphs ready`;
  const hint = "No need to wait: open a passage below to edit it yourself, Keep it or Declare it, or work through the blue phrase hints. Each paragraph's rewrites appear as soon as they are ready.";
  let detail;
  if (p.elapsed == null) detail = `${p.rewriter} · starting`;
  else if (!p.seconds_per_paragraph && p.running_for != null) {  // nothing timed yet: show the work in hand rather than a frozen bar
    const one = Math.abs(p.elapsed - p.running_for) < 5;  // the same clock twice says nothing more
    detail = `${p.rewriter} · writing paragraph ${p.ready + 1}${one ? "" : ` for ${clockText(p.running_for)}`} · ${clockText(p.elapsed)} elapsed · time left shows once a paragraph has been timed`;
  } else {
    const est = rewriteEstimate(p);
    detail = `${p.rewriter} · ${est.percent}% · ${clockText(p.elapsed)} elapsed · ${leftText(est.remaining)}`;
  }
  return { head, detail, hint, done: false };
}

// The scan's three steps as the author sees them: Scanning (sending, reading, scoring), Analyzing (which paragraphs
// drive each flag), Loading (style examples, then the underlines in Word).
// A later scan has no loading step of its own (the style examples are already loaded): two steps.
export function scanStep(sp, est, sentFor = 0, first = true) {
  const of = first ? 3 : 2;
  const step1 = `Scanning – Step 1 of ${of}`, step2 = `Analyzing – Step 2 of ${of}`, step3 = first ? "Loading – Step 3 of 3" : step2;
  const phase = sp?.phase;
  if (phase === "reading") return { head: step1, detail: say(`reading the document · ${clockText(sp.elapsed)} elapsed`) };
  if (phase === "scoring") return { head: step1, detail: `${sp.done} of ${sp.total} stretches · ${est.percent}% · ${clockText(sp.elapsed)} elapsed · ${leftText(est.remaining)}` };
  if (phase === "pinpointing") return { head: step2, detail: `finding which paragraphs drive each flag: ${sp.done} of ${sp.total} · ${est.percent}% · ${clockText(sp.elapsed)} elapsed · ${leftText(est.remaining)}` };
  if (phase === "finishing") return { head: step3, detail: `loading your style examples (first scan only) · ${clockText(sp.elapsed)} elapsed` };
  if (phase === "marking") return { head: step3, detail: say("underlining the findings in Word") };
  return { head: step1, detail: say(`sending the document to the service on this PC · ${clockText(sentFor)}`) };
}

// ------------------------------------------------------------------ how long each step took (beside the Scan button)

export function durationText(seconds) {
  const s = Math.round(seconds || 0);
  if (s < 1) return "under 1 sec";
  if (s < 60) return `${s} sec`;
  const mins = Math.round(s / 60);
  return mins < 60 ? `${mins} min` : `${Math.floor(mins / 60)} h ${mins % 60} min`;
}

export function stepTimesText(seconds) {
  return seconds.map((s, i) => `Step ${i + 1}: ${durationText(s)}`);
}

// The steps already over while the scan still runs, from the service's progress. `since`: seconds since Scan was pressed.
export function liveSteps(sp, since, first = true) {
  if (sp?.phase === "pinpointing") return [since - sp.phase_elapsed];
  if (sp?.phase !== "finishing" || sp.analyzing == null) return [];
  const one = since - sp.phase_elapsed - sp.analyzing;
  return first ? [one, sp.analyzing] : [one];  // a later scan's second step runs on until the underlines are in
}

// Every step once the scan is over. `answered`: seconds until the service replied; `marking`: seconds underlining
// after that; `timings`: what the service itself spent analyzing and loading.
export function finalSteps(answered, marking, timings, first = true) {
  if (!timings) return [];  // an older service, still running: keep what its progress showed
  const { analyzing, loading } = timings;
  const one = Math.max(0, answered - analyzing - loading);
  return first ? [one, analyzing, loading + marking] : [one, analyzing + loading + marking];
}

// After a scan: how long it took, which scan this is, and how passages relate to the paragraphs that get rewrites.
export function scanSummary(passages, seconds, count, onRequest = false, short = false) {
  const lead = `Scan ${count} took ${clockText(seconds)}`;
  if (!passages.length) return short ? `${lead}. ${TOO_SHORT}` : `${lead}: nothing flagged.`;
  const marked = passages.filter((p) => p.group === "strong" || p.group === "mild")
    .reduce((n, p) => n + p.paragraphs.filter((x) => x.key !== false).length, 0);
  const flagged = `${passages.length} passage${passages.length === 1 ? "" : "s"} flagged`;
  if (onRequest) return `${lead}: ${flagged}. Open a paragraph and ask Claude for rewrites; nothing is sent until you do.`;
  return `${lead}: ${flagged}. Rewrites are written for their ${marked} marked paragraph${marked === 1 ? "" : "s"} in Strong and Mild passages; Weak ones on request.`;
}

export function noRewriteText(passage, refused = [], hasSection = false) {
  const n = passage.paragraphs.length;
  const base = refused.length
    ? `No draft for this paragraph could be used: ${refused.map((r) => "one " + r).join("; ")}. A rewrite has to keep every number and name and add no stock phrasing.`
    : `The drafts written for this paragraph did not lower the passage's score (${Number(passage.score).toFixed(2)}), so none is shown.`;
  const alone = `${base} This paragraph is one of ${n} in the passage, so changing it alone moves the score little.`;
  if (n < 2) return base;
  return hasSection ? `${alone} Try Whole passage, or edit it yourself.` : alone;
}

export function aboutText(seconds) {
  if (seconds < 60) return "under a minute";
  const mins = Math.round(seconds / 60);
  return mins < 60 ? `about ${mins} min` : `about ${Math.floor(mins / 60)} h ${mins % 60} min`;
}

const moveLabel = (move) => (move.left == null ? "Move to next in line" : `Move to next in line (wait ${aboutText(move.left)})`);

// The open paragraph while its rewrites are written: a clock, a bar and the time left, from the average this PC has
// taken per paragraph. ``dt`` is the seconds since the service last answered, so the clock moves between polls.
export function waitingProgress(s, dt = 0, heading = "Writing suggestions for this paragraph") {
  const per = s.seconds_per_paragraph;
  const left = s.left == null ? null : Math.max(0, s.left - dt);
  const usual = s.sends_text ? "Claude usually takes under a minute" : "usually a few minutes on this PC";
  const hint = "They appear here when ready. No need to wait: edit the paragraph yourself, or open another passage.";
  if (s.state === "running") {
    const ran = (s.running_for || 0) + dt;
    if (!per || left == null) return { head: heading, detail: `${clockText(ran)} elapsed · ${usual}; time left shows once a paragraph has been timed`, percent: null, hint };
    const detail = left > 0 ? `${clockText(ran)} elapsed · ${leftText(left)}` : `${clockText(ran)} elapsed · longer than usual (${aboutText(per)}); still writing`;
    return { head: heading, detail, percent: Math.min(95, Math.round((100 * ran) / per)), hint };
  }
  const n = s.ahead || 0;
  const head = n ? `Waiting its turn: ${n} paragraph${n === 1 ? "" : "s"} ahead of this one` : "Next in line";
  const detail = left == null ? (s.sends_text ? `${usual} a paragraph` : "usually a few minutes a paragraph on this PC") : `${aboutText(left)} until ready`;
  return { head, detail, percent: null, hint, ...(s.move && { move: moveLabel(s.move) }) };
}

export function suggestButton(s) {
  return s.sends_text
    ? { label: "Ask Claude to rewrite this paragraph", note: "Sends this paragraph to Anthropic; it leaves this PC." }
    : { label: "Suggest rewrites", note: `Written on this PC; takes ${s.seconds_per_paragraph ? aboutText(s.seconds_per_paragraph) : "a few minutes"}.` };
}

/** What the open card shows from a suggestion: redraw only when this changes, so focus and messages survive polling. */
export function cardKey(s) {
  if (!s) return "none";
  return JSON.stringify([s.state, s.ahead || 0, !!s.sends_text, s.reason || "", s.refused || [], (s.rewrites || []).map((r) => [r.text, r.score])]);
}

// ------------------------------------------------------------------ rewrites for this passage

/** What an offer (a set of paragraph rewrites, or the whole passage) would do. ``n`` is the passage's paragraph count. */
export function offerLine(offer, n, whole = false) {
  const count = offer.paragraphs.length;
  const head = whole && count === n ? `Replace all ${n} paragraphs` : `Replace ${count} of ${n} paragraphs`;
  if (offer.reaches === "clear") return `${head} → Clear`;
  if (offer.reaches === "line") return `${head} → under the line`;
  return `${head} → ${offer.toward != null ? `${pct(offer.toward)} of the way to clear` : "a lower score"}`;
}

export function offerDetail(offer, before, numberOf = (pos) => pos + 1) {
  const which = offer.paragraphs.map((x) => `¶${numberOf(x.pos)}`).join(", ");
  return `${which} · ${Number(before).toFixed(2)} → ${Number(offer.score).toFixed(2)}`;
}

export const replaceSetLabel = (n) => (n === 1 ? "Replace this paragraph" : `Replace these ${n}`);

// What would leave this PC, said on the button's own screen (Claude only).
const sendsNote = (n) => (n === 1
  ? "Sends this paragraph to Anthropic; it leaves this PC."
  : `Sends these ${n} paragraphs to Anthropic; they leave this PC.`);

export function passageAsk(pr) {
  const n = pr.to_write.length, per = pr.seconds_per_paragraph, done = pr.total - n;
  const label = !done ? "Rewrite paragraph by paragraph" : n === 1 ? "Rewrite the other paragraph" : `Rewrite the other ${n} one by one`;
  const had = done ? `${done} of ${pr.total} are already written` : "";
  if (pr.sends_text) return { label, note: had ? `${had}. ${sendsNote(n)}` : sendsNote(n) };
  const time = `${per ? aboutText(n * per) : n === 1 ? "a few minutes" : "a few minutes each"} on this PC`;
  return { label, note: [had || (n > 1 ? `${n} paragraphs` : "1 paragraph"), time].join(" · ") };
}

export function wholeAsk(pr, n) {
  let note = "a few minutes a paragraph on this PC";
  if (pr.sends_text) note = sendsNote(n);
  else if (pr.whole_seconds) note = `${aboutText(pr.whole_seconds)} on this PC`;
  // first choice only once every paragraph is written and no set of them is enough
  const label = pr.whole?.reason ? `Try all ${n} together again` : `Rewrite all ${n} together`;
  return { label, note, primary: pr.total > 0 && pr.written === pr.total && !pr.combo };
}

/** What became of a one-go rewrite that has nothing to offer. */
export function wholeResult(whole) {
  return whole.state === "unavailable" ? whole.reason : `Finished: nothing to show, and your text is unchanged. ${whole.reason}`;
}

export const noComboText = () => "Even together, the drafts for these paragraphs do not lower the passage enough. Rewriting the whole passage in one go may.";

/** The passage's paragraphs being written: how many so far, the clock and the time left. */
export function passageWait(busy, written, total, dt = 0, sendsText = false) {
  const ahead = busy.ahead || 0;
  let head = "Writing rewrites for this passage";
  if (busy.state !== "running") head = ahead ? `Waiting its turn: ${ahead} paragraph${ahead === 1 ? "" : "s"} ahead` : "Next in line";
  const bits = [`${written} of ${total} paragraphs written so far`];
  if (busy.elapsed != null) bits.push(`${clockText(busy.elapsed + dt)} elapsed`);
  if (busy.left != null) bits.push(leftText(Math.max(0, busy.left - dt)));
  else bits.push(sendsText ? "Claude usually takes under a minute a paragraph" : "usually a few minutes a paragraph on this PC");
  return { head, detail: bits.join(" · "), percent: total ? Math.round((100 * written) / total) : null,
    ...(busy.move && { move: moveLabel(busy.move) }) };
}

// ------------------------------------------------------------------ Create rewrites for all

const runSize = (n, per) => `${n} paragraph${n === 1 ? "" : "s"}, ${per ? aboutText(n * per) : "a few minutes each"} on this PC`;
export const createAllLabel = (n, per) => `Create rewrites for all: ${runSize(n, per)}`;
export const resumeLabel = (n, per) => `Resume: ${runSize(n, per)}`;

/** The run's line in the list header, from /all-status; null when there is nothing to show. */
export function runLine(run) {
  if (run.state === "running") {
    const left = run.left != null ? leftText(run.left) : "time left shows once a paragraph has been timed";
    return { head: `Creating rewrites for all – ${run.done} of ${run.total} paragraphs`, detail: `${left} · ${clockText(run.elapsed)} elapsed`, action: "stop" };
  }
  if (run.state !== "paused" && run.state !== "stopped") return null;
  return { head: `Rewriting stopped after ${run.done} of ${run.total} paragraphs`, detail: run.reason || (run.state === "stopped" ? "You stopped it." : ""), action: "resume" };
}

// ------------------------------------------------------------------ phrase hints

export function phraseLine(hit) {
  const name = hit.phrase === hit.label ? `"${hit.label}"` : hit.label;
  if (!hit.own_hits) return `${name}: ${hit.ai_hits} times in the AI samples; never in your writing`;
  return `${name}: ${times(hit.ratio)}× more common in the AI samples than in your writing`;
}

// Underline only what the selected group button shows: one group, the phrase hints, or (All findings) everything.
export function underlined(filter, kind) {
  return filter === "all" || filter === kind;
}

// What the passage view says after a Replace; the meter shows the rest.
export function replacedText(res) {
  if (res.clears) return "Replaced. The passage is now clear. Recorded in the review log.";
  if (res.progress != null) return `Replaced. The passage has moved ${pct(res.progress)} of the way to clear. Recorded in the review log.`;
  return "Replaced. Recorded in the review log.";
}

// The author's answer on a passage, as the panel shows it.
export function decisionText(status) {
  if (status === "kept") return "Kept: you said this is your own writing. Recorded in the review log.";
  if (status === "disclosed") return "Declared AI-assisted. The disclosure report will list it. Recorded in the review log.";
  return "";
}

// How a listed alternative for a phrase hint is graded, from counts in your writing and the AI samples.
export function alternativeLine(a) {
  if (a.computed) return a.why || "the same words, punctuated plainly";
  if (a.grade === "rare") return "too rare in the samples to grade";
  const counts = `${a.own_per_10k} per 10,000 words in your writing, ${a.ai_per_10k} in the AI samples`;
  return `${a.grade === "yours" ? "sounds like you" : "neutral"}: ${counts}`;
}

// An in-context version of a sentence: graded by how far it moves the flagged passage holding it.
export function contextLabel(v) {
  if (v.toward == null) return "not in a flagged passage, so not graded";
  if (v.toward <= 0) return "does not move the passage's score";
  return `moves the passage ${pct(v.toward)} of the way to clear`;
}

export function contextWaitText(job) {
  return `Writing three versions of this sentence with ${job.rewriter} · ${clockText(job.elapsed || 0)}`;
}


// Same as provenance.addin.phrases.sentence_span: the sentence holding text[start:end].
export function sentenceSpan(text, start, end) {
  let s = 0;
  for (const m of text.slice(0, start).matchAll(/[.!?]["'”’)]*\s+/g)) s = m.index + m[0].length;
  const from = Math.max(end, s);
  const m = /[.!?]["'”’)]*/.exec(text.slice(from));
  return [s, m ? from + m.index + m[0].length : text.length];
}

// Claude's token use so far, as counted on this PC, for the settings panel.
export function usageLine(u) {
  if (!u || !u.requests) return "";
  const n = (x) => Number(x || 0).toLocaleString("en-US");
  return `Claude so far: ${u.requests} request(s), ${n(u.input_tokens)} tokens sent, ${n(u.output_tokens)} written back (counted on this PC, for estimating the cost).`;
}

// A listed word swap changed a paragraph's text: its passage entry, underlines, suggestions and place in the panel follow
// it to the new hash, so Replace still finds it. Returns the entry, or null for a paragraph outside every passage.
export function moveHash(S, old, neu, text) {
  const entry = S.byHash.get(old);
  if (!entry) return null;
  S.byHash.delete(old);
  entry.para.hash = neu;
  entry.para.text = text;
  S.byHash.set(neu, entry);
  for (const m of [S.annIds, S.sugg]) if (m.has(old)) { m.set(neu, m.get(old)); m.delete(old); }
  for (const [id, h] of S.hashByAnn) if (h === old) S.hashByAnn.set(id, neu);
  for (const s of [S.fetched, S.dismissed]) if (s.delete(old)) s.add(neu);
  if (S.states && old in S.states) { S.states[neu] = S.states[old]; delete S.states[old]; }
  if (S.current === old) S.current = neu;
  return entry;
}

export const rescanText = (zone) => `Scanned this passage again: it is now ${zone}.`;

/** A passage scanned again: the hints in its paragraphs (``indexes``, Word paragraph numbers) give way to ``hits``, in
 * page order; the other hints keep their dismissals, their done marks and their versions jobs. */
export function replaceHints(S, indexes, hits) {
  const kept = S.phrases.map((h, k) => ({ h, k })).filter(({ h }) => !indexes.has(h.word_index));
  const all = [...kept, ...hits.map((h) => ({ h, k: null }))]
    .sort((a, b) => (a.h.word_index - b.h.word_index) || (a.h.start - b.h.start));
  const to = new Map(all.map(({ k }, i) => [k, i]).filter(([k]) => k !== null));
  for (const name of ["phraseDismissed", "phraseDone"]) {
    S[name] = new Set([...S[name]].filter((k) => to.has(k)).map((k) => to.get(k)));
  }
  S.contextJobs = new Map([...S.contextJobs].filter(([k]) => to.has(k)).map(([k, v]) => [to.get(k), v]));
  S.phrases = all.map(({ h }) => h);
}

// ------------------------------------------------------------------ page order and navigation

const firstIndex = (p) => {
  const at = p.paragraphs.map((x) => x.word_index).filter((i) => i != null);
  return at.length ? Math.min(...at) : Infinity;
};

/** Passages in the order they appear on the page (the author reads in Word); ones not found in Word go last. */
export function pageOrder(passages) {
  return [...passages].sort((a, b) => (firstIndex(a) - firstIndex(b)) || ((a.window ?? 0) - (b.window ?? 0)));
}

/** A marked paragraph still waiting for the author: drives the score, not replaced, not dismissed. */
const live = (para, dismissed) => para.key !== false && !para.replaced && !dismissed.has(para.hash);

/** Some paragraph of this passage has rewrites ready to put in. */
export function readyToReplace(passage, states, dismissed, passageStates = {}) {
  if (passageStates[passage.id] === "ready") return true;  // a rewrite of the passage as a whole
  return passage.paragraphs.some((x) => live(x, dismissed) && states[x.hash]?.state === "ready" && (states[x.hash].count || 0) > 0);
}

/** What a tab (and the Ready-to-replace tick) shows, in page order. */
export function visiblePassages(passages, { filter = "all", readyOnly = false } = {}, states = {}, dismissed = new Set(), passageStates = {}) {
  return pageOrder(passages).filter((p) => (filter === "all" || p.group === filter || p.first_group === filter)
    && (!readyOnly || readyToReplace(p, states, dismissed, passageStates)));
}

/** The Next / n-of-N order: what the filter shows, plus the passage on screen at its page position even when the
 * filter no longer lists it (its last ready rewrite went in, or Word opened it from another tab). */
export function navList(passages, opts, states, dismissed, currentId, passageStates = {}) {
  const shown = new Set(visiblePassages(passages, opts, states, dismissed, passageStates).map((p) => p.id));
  return pageOrder(passages).filter((p) => shown.has(p.id) || (currentId != null && p.id === currentId));
}

/** Next and Previous wait while the pane is writing a change into the document. */
export function canStep(list, id, dir, busy) {
  return !busy && stepIn(list, id, dir) != null;
}

/** The list status of one paragraph, from a fresh /suggestions answer for it. */
export function patchState(states, hash, s) {
  const was = states[hash] || {};
  const now = { ...was, state: s.state, count: (s.rewrites || []).length };
  if (s.ahead != null) now.ahead = s.ahead;
  return { ...states, [hash]: now };
}

/** With nothing flagged and no phrase hints the tabs hide, so the list goes back to All. */
export function listFilter(filter, passages, phrases) {
  return passages || phrases ? filter : "all";
}

export function stepIn(list, id, dir) {
  const i = list.findIndex((x) => x.id === id);
  return i < 0 ? null : list[i + dir] ?? null;
}

export function positionText(list, id) {
  const i = list.findIndex((x) => x.id === id);
  return i < 0 ? "" : `${i + 1} of ${list.length}`;
}

export function nextMarkedParagraph(passage, hash, dismissed = new Set()) {
  const i = passage.paragraphs.findIndex((x) => x.hash === hash);
  return passage.paragraphs.slice(i + 1).find((x) => live(x, dismissed))?.hash ?? null;
}

export function stepHint(phrases, k, dir, gone = new Set()) {
  for (let i = k + dir; i >= 0 && i < phrases.length; i += dir) if (!gone.has(i)) return i;
  return null;
}

/** Whether a Word event moves the pane: never in the middle of a change; an underline click always; a cursor move only
 * while reading (List, Passage, Phrase), so Settings and the em-dash preview keep what the author was doing. */
/** What a cursor move in Word does to the view: "same" (still in what is shown: the passage's paragraph, or the
 * paragraph holding the hint), "open" (another flagged paragraph), or "away" (somewhere unflagged). */
export function cursorAction({ view, h, current, hintHash, flagged }) {
  if (view === "passage" && h === current) return "same";
  if (view === "phrase" && h === hintHash) return "same";
  return flagged ? "open" : "away";
}

export function shouldFollow({ view, busy, cause }) {
  if (busy) return false;
  if (cause === "click") return true;
  return ["list", "passage", "phrase"].includes(view);
}

// ------------------------------------------------------------------ the meter: Strong → Mild ┃ Clear

/** Where each zone sits on the meter, 0 at the Strong end and 1 at the Clear end; the flag line is at 0.65 and the
 * Weak band ("under the line, but close") is the first stretch of Clear. */
export const METER = { strong: [0, 0.35], mild: [0.35, 0.65], weak: [0.65, 0.82], clear: [0.82, 1] };
const FLAG_AT = 0.65;

const lerp = (x, x0, x1, y0, y1) => (x1 === x0 ? y0 : y0 + ((x - x0) * (y1 - y0)) / (x1 - x0));
const clamp = (x, [lo, hi]) => Math.min(hi, Math.max(lo, x));

/** A probability placed on the meter by the thresholds the groups are cut at. */
export function meterPosition(prob, T) {
  const p = Math.min(1, Math.max(0, Number(prob)));
  if (p >= T.strong) return lerp(p, 1, T.strong, 0, 0.35);
  if (p >= T.flag) return lerp(p, T.strong, T.flag, 0.35, FLAG_AT);
  if (p >= T.weak) return lerp(p, T.flag, T.weak, FLAG_AT, 0.82);
  return lerp(p, T.weak, 0, 0.82, 1);
}

const ZONE_LABEL = { strong: "Strong", mild: "Mild", weak: "Weak: under the line, but close", clear: "Clear" };
const flaggedAtScan = (p) => p.first_group === "strong" || p.first_group === "mild";

/** One meter for a passage: where it sits, which zone it is in, and how far the author's changes have taken it. */
export function meterModel(p, T) {
  // the author's replacements took a flagged passage under the line: the service regroups it Weak (or none, "cleared")
  const nowClear = p.group === "cleared" || (flaggedAtScan(p) && p.group === "weak");
  const zone = nowClear ? "clear" : (p.group in METER ? p.group : "clear");
  let position = clamp(meterPosition(p.score, T), METER[zone]);
  const moved = p.progress != null && flaggedAtScan(p);
  if (moved) {  // the probability is flat near the top: the raw-score progress moves the marker, as Your changes says
    const start = clamp(meterPosition(p.first_score ?? p.score, T), METER[p.first_group]);
    position = Math.max(position, start + Number(p.progress) * (FLAG_AT - start));
  }
  const label = ZONE_LABEL[zone];
  let changes = "";
  if (flaggedAtScan(p) && zone === "clear") changes = "Your changes: cleared";
  else if (moved) changes = `Your changes: ${pct(p.progress)} of the way to clear`;
  const valueText = moved && zone !== "clear" ? `${label}, ${pct(p.progress)} of the way to clear` : label;
  return { position, zone, label, changes, valueText };
}

/** The decimals, behind Details. */
export function detailsRows(p, T) {
  const f = (x) => Number(x).toFixed(2);
  const rows = [["Score now", f(p.score)]];
  if (p.first_score != null && f(p.first_score) !== f(p.score)) rows.push(["Score at the scan", f(p.first_score)]);
  rows.push(["Flag line", f(T.flag)], ["Strong from", f(T.strong)], ["Passage", String(p.id)],
    ["Paragraphs driving it", pinpointSummary(p) || "all of them"]);
  return rows;
}

// ------------------------------------------------------------------ the status on each list item

/** What a list item says about its rewrites, from the one-request states (GET /suggestion-states). */
export function badgeFor(passage, states = {}, dismissed = new Set(), sendsText = false, passageStates = {}) {
  if (passage.decision === "kept") return { text: "Kept", kind: "done" };
  if (passage.decision === "disclosed") return { text: "Declared AI-assisted", kind: "done" };
  if (passage.group === "cleared" || ((passage.first_group === "strong" || passage.first_group === "mild") && passage.group === "weak")) {
    return { text: "Clear", kind: "done" };
  }
  const keyed = passage.paragraphs.filter((x) => x.key !== false);
  const marked = keyed.length ? keyed : passage.paragraphs;
  if (marked.length && marked.every((x) => dismissed.has(x.hash))) return { text: "Dismissed", kind: "off" };
  const liveOnes = marked.filter((x) => !x.replaced && !dismissed.has(x.hash));
  const st = liveOnes.map((x) => states[x.hash]).filter(Boolean);
  const ready = st.filter((s) => s.state === "ready").reduce((n, s) => n + (s.count || 0), 0);
  if (ready) return { text: `${ready} rewrite${ready === 1 ? "" : "s"} ready`, kind: "ready" };
  if (passageStates[passage.id] === "ready") return { text: "Rewrite for the passage ready", kind: "ready" };
  if (st.some((s) => s.state === "running")) return { text: "Writing…", kind: "busy" };
  const queued = st.filter((s) => s.state === "pending");
  if (queued.length) return { text: `In queue (#${Math.min(...queued.map((s) => s.ahead || 0)) + 1})`, kind: "queue" };
  if (st.some((s) => s.state === "on_request")) return { text: sendsText ? "Ask Claude" : "Ask for rewrites", kind: "ask" };
  if (st.some((s) => s.state === "unavailable")) return { text: "Rewriter unavailable", kind: "none" };
  if (marked.some((x) => x.replaced)) return { text: "Replaced", kind: "done" };
  if (liveOnes.length && st.length === liveOnes.length && st.every((s) => s.state === "ready")) return { text: "No rewrite: see why", kind: "none" };
  return { text: "", kind: "" };
}

// ------------------------------------------------------------------ compare with original

/** Word-level differences between the original and a rewrite (longest common subsequence over words and spaces). */
export function wordDiff(before, after) {
  const a = String(before).split(/(\s+)/).filter(Boolean), b = String(after).split(/(\s+)/).filter(Boolean);
  const dp = Array.from({ length: a.length + 1 }, () => new Array(b.length + 1).fill(0));
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
  }
  const out = [];
  const push = (op, text) => { const last = out[out.length - 1]; if (last?.op === op) last.text += text; else out.push({ op, text }); };
  let i = 0, j = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) { push("same", a[i]); i++; j++; }
    else if (dp[i + 1][j] >= dp[i][j + 1]) push("del", a[i++]);
    else push("add", b[j++]);
  }
  while (i < a.length) push("del", a[i++]);
  while (j < b.length) push("add", b[j++]);
  return out;
}

// ------------------------------------------------------------------ the Showing-in-Word box

/** The first words of a paragraph, cut at a word boundary. */
export function opening(text, n = 90) {
  const t = String(text ?? "");
  if (t.length <= n) return t;
  let cut = t.slice(0, n);
  if (!/\s/.test(t[n])) cut = cut.slice(0, Math.max(cut.lastIndexOf(" "), 1));
  return cut.trimEnd() + "…";
}

/** Where the paragraph the pane shows sits: its section and its place in the passage. */
export function showingWhere(passage, hash) {
  const n = passage.paragraphs.length, i = passage.paragraphs.findIndex((x) => x.hash === hash);
  const where = n === 1 ? "this passage's only paragraph" : `paragraph ${i + 1} of ${n} in this passage`;
  return passage.section ? `${passage.section} · ${where}` : where;
}

// ------------------------------------------------------------------ where rewrites are written

export function rewriterChip(settings) {
  return settings?.claude_opt_in ? "Rewrites: Claude, text leaves this PC" : "Rewrites: on this PC";
}

export const REWRITER_CARDS = {
  local: { title: "On this PC", note: "Private, slow: minutes per paragraph" },
  claude: { title: "Claude", note: "Fast; text leaves this PC; paid per use" },
};

// ------------------------------------------------------------------ plain words for the author

export const COPY = {
  serviceDown: "The review service on this PC isn't running. Start it the way the setup guide shows, then press Try again.",
  testMode: "The review service is running without its detector, so it cannot scan. Restart it the way the setup guide shows.",
  modelsDown: "The program that writes rewrites on this PC isn't running. Start it, then press Check again.",
  notInstalled: "not installed on this PC",
  phrasesNotReady: "Phrase hints need your own writing samples and the AI samples; they appear once the service has loaded them.",
  expired: "The service restarted, so this scan expired; press Rescan.",
  leftParagraph: "Your cursor has left this paragraph.",
  editedParagraph: "You've changed this paragraph since the scan; these rewrites are for the old text.",
  saveFirst: "Save the document first: Keep and Replace are recorded against the file.",
  phraseHint: "A hint, not a finding: people use these too. Keep it if it is how you write; otherwise say it your own way.",
  tables: (n) => `${n} passage${n === 1 ? " in tables was not checked closely and is" : "s in tables were not checked closely and are"} not underlined.`,
  paragraphsMoved: "Paragraphs were added or removed in this passage. Scan the whole document again.",
  dashSummary: (n) => (n === 1 ? "1 change, to the punctuation its sentence needs." : `${n} changes, each to the punctuation its sentence needs.`),
  bulkSummary: (n) => (n === 1 ? "1 change, to the first option listed for it." : `${n} changes, each to the first option listed for it.`),
  dashDone: (changed, missed) => `Changed ${changed}.${missed ? ` ${missed} could not be found (their paragraphs changed); Rescan.` : ""} Use Undo in Word to reverse.`,
};

// ------------------------------------------------------------------ Word's theme, and edits in Word

/** Whether Word's body background is dark; null when the colour cannot be read (then the system setting decides). */
export function isDarkColour(hex) {
  const m = /^#?([0-9a-f]{6})$/i.exec(String(hex ?? "").trim());
  if (!m) return null;
  const n = parseInt(m[1], 16);
  const lum = (0.2126 * ((n >> 16) & 255) + 0.7152 * ((n >> 8) & 255) + 0.0722 * (n & 255)) / 255;
  return lum < 0.4;
}

/** The cursor's paragraph is the shown paragraph with the author's edits in it (same opening or same ending), rather than
 * some other paragraph. Word gives no stable id for a paragraph across edits, so this is judged from the text. */
export function editedVersionOf(was, now) {
  const a = normalise(was), b = normalise(now);
  if (!a || !b || a === b) return false;
  const need = Math.min(20, Math.floor(a.length / 2));
  let pre = 0;
  while (pre < a.length && pre < b.length && a[pre] === b[pre]) pre++;
  let suf = 0;
  while (suf < a.length && suf < b.length && a[a.length - 1 - suf] === b[b.length - 1 - suf]) suf++;
  return pre >= need || suf >= need;
}

/** The one line pinned at the top of the list after a scan. */
export function statusLine(passages, hints, when, short = false) {
  const bits = [];
  if (passages) bits.push(`${passages} passage${passages === 1 ? "" : "s"}`);
  if (hints) bits.push(`${hints} phrase hint${hints === 1 ? "" : "s"}`);
  return `${bits.length ? bits.join(" · ") : short ? TOO_SHORT : "Nothing flagged"} · scanned ${when}`;
}

/** Why Replace, Keep or a phrase change cannot be recorded yet, or null. The service files them under the name the
    document had when it was scanned, so a scan made before the first save has to be made again. */
export function saveProblem(urlNow, scanPath, saveText) {
  if (!urlNow) return saveText;
  return scanPath ? null : "This document had not been saved when it was scanned. Press Scan again, then retry.";
}

/** Word's own errors ("GeneralException") say nothing alone, so name the call that failed. */
export function errorText(e) {
  const at = e?.debugInfo?.errorLocation;
  return at ? `${e.message} (Word step: ${at})` : e?.message;
}

/** The passage section before the service has answered: still asking, and for how long, or why it could not. */
export function passageLoading(seconds, error) {
  if (error) return `Could not get this passage's rewrites: ${error} Trying again every 5 seconds.`;
  const s = Math.floor(seconds);
  return `Checking for rewrites of this passage…${s ? ` ${s} s so far` : ""}`;
}

/** What the This paragraph tab has behind it, in a word or two (from the service's answer for the paragraph). */
export function paragraphNote(s) {
  if (!s || s.state === "unknown") return "";
  if (s.state === "pending" || s.state === "running") return "writing…";
  if (s.state === "on_request") return "not written";
  if (s.state === "unavailable") return "failed";
  return s.rewrites?.length ? `${s.rewrites.length} ready` : "none found";
}

/** The same for the Whole passage tab (from its passage-rewrites answer). */
export function passageNote(pr) {
  if (!pr) return "checking…";
  if (pr.combo || pr.whole?.offer) return "ready";
  if (pr.busy) return `${pr.written} of ${pr.total}`;
  if (["pending", "running"].includes(pr.whole?.state)) return "writing…";
  if (pr.total && pr.written === pr.total) return "none found";
  return pr.whole?.reason ? "no gain" : "";
}

/** A replacement under way: its step, and how long that step has taken. */
export function replaceStep(step, seconds) {
  const s = Math.floor(seconds);
  return `${step}…${s ? ` ${s} s so far` : ""}`;
}

/** The reasons shown under Why. The parentheses one is left out: nearly any text without them gets it, so it says
 * nothing about this passage ("paren rate" is how older calibrations worded it). */
export function whyLine(reasons) {
  return (reasons || []).filter((r) => !/parenthes|paren rate/.test(r)).join("; ");
}

// ------------------------------------------------------------------ the nine kinds of check, one at a time

/** In the order they are worked through: the four hints (quick, a click each), then the scored findings, then notes. */
export const TYPES = [
  ["symbols", "Symbols and formatting"], ["words", "Words"], ["phrases", "Phrases"], ["patterns", "Patterns"],
  ["paragraphs", "Paragraphs"], ["passages", "Passages"], ["rhythm", "Rhythm and variety"], ["tables", "Tables"], ["short", "Too short to judge"],
];
export const HINT_TYPES = ["symbols", "words", "phrases", "patterns"];
const FIRST_SIX = ["symbols", "words", "phrases", "patterns", "paragraphs", "passages"];
const RHYTHM = /variety|rhythm|uniform|predictab|varied|sentence/i;
const FLAGGED = ["strong", "mild", "weak"];

const blank = () => ({ found: 0, fixed: 0, kept: 0, gone: 0, left: 0, working: 0, ready: 0 });
const isBusy = (s) => s && (s.state === "pending" || s.state === "running");

/** A passage as the author has dealt with it: kept or declared, cleared (by rewriting or editing), or still open. */
export function passageStatus(p, dismissedParas = new Set()) {
  if (p.decision) return "kept";
  if (p.group === "cleared" || ((p.first_group === "strong" || p.first_group === "mild") && p.group === "weak")) return "fixed";
  const keyed = p.paragraphs.filter((x) => x.key !== false);
  const marked = keyed.length ? keyed : p.paragraphs;
  if (marked.length && marked.every((x) => dismissedParas.has(x.hash))) return "kept";
  return "left";
}

/** For each kind of check: how many there were, and what became of them. ``phrases`` is the list of hints, tagged by kind. */
export function typeCounts({ phrases, done, dismissed, gone, passages, states, passageStates, dismissedParas, tables, short }) {
  const c = Object.fromEntries(TYPES.map(([id]) => [id, blank()]));
  phrases.forEach((hit, k) => {
    const t = c[HINT_TYPES.includes(hit.kind) ? hit.kind : "phrases"];
    t.found += 1;
    if (done.has(k)) t.fixed += 1;
    else if (gone.has(k)) t.gone += 1;
    else if (dismissed.has(k)) t.kept += 1;
    else t.left += 1;
  });
  for (const p of passages) {
    if (!FLAGGED.includes(p.first_group) && !FLAGGED.includes(p.group)) continue;
    const status = passageStatus(p, dismissedParas);
    const rows = [c.passages, ...(hasRhythmReason(p) ? [c.rhythm] : [])];
    const keyed = p.paragraphs.filter((x) => x.key !== false);
    let busy = false, ready = false;
    for (const x of keyed) {
      const t = c.paragraphs;
      t.found += 1;
      if (x.replaced) t.fixed += 1;
      else if (p.decision || dismissedParas.has(x.hash)) t.kept += 1;
      else if (p.group === "cleared") t.gone += 1;
      else {
        t.left += 1;
        const s = states[x.hash];
        if (isBusy(s)) { t.working += 1; busy = true; }
        if (s && s.state === "ready" && s.count > 0) { t.ready += 1; ready = true; }
      }
    }
    for (const t of rows) {
      t.found += 1;
      if (status === "left") {
        t.left += 1;
        if (busy) t.working += 1;
        if (ready || passageStates[p.id] === "ready") t.ready += 1;
      } else t[status] += 1;
    }
  }
  c.tables.found = c.tables.left = tables.length;
  c.short.found = c.short.left = short.length;
  return c;
}

/** The words on one cell of the summary. */
export function typeCell(id, c, { edited = false } = {}) {
  const label = TYPES.find(([t]) => t === id)[1];
  if (id === "tables") return { label, main: c.found ? `${c.found} not checked closely` : "none found", sub: c.found ? "not underlined" : "", state: c.found ? "open" : "none" };
  if (id === "short") return { label, main: c.found ? `${c.found} too short to judge` : "none found", sub: c.found ? "not scored" : "", state: c.found ? "open" : "none" };
  const bits = [];
  if (c.found) bits.push(`${c.found} found`);
  if (c.fixed) bits.push(`${c.fixed} fixed`);
  if (c.kept) bits.push(`${c.kept} kept`);
  if (c.gone) bits.push(`${c.gone} cleared by a rewrite`);
  if (c.working) bits.push(`${c.working} writing`);
  if (c.ready) bits.push(`${c.ready} ready`);
  if (edited && c.ready) bits.push("may refresh after your edits");
  if (!c.found) return { label, main: "none found", sub: "", state: "none" };
  return { label, main: c.left ? `${c.left} left` : "✓ all dealt with", sub: bits.join(" · "), state: c.left ? "open" : "done" };
}

/** The first of the six checks that still has something left: where to begin. */
export function startHere(counts) {
  return FIRST_SIX.find((id) => counts[id]?.left > 0) || null;
}

/** Hints in a paragraph a rewrite replaced whose words are no longer in it: they went with the rewrite. */
export function clearedHits(phrases, oldHash, oldText, newText, done) {
  const now = newText.toLowerCase();
  const out = [];
  phrases.forEach((hit, k) => {
    if (hit.hash !== oldHash || done.has(k)) return;
    const matched = oldText.slice(hit.start, hit.start + hit.length).trim().toLowerCase();
    if (matched && !now.includes(matched)) out.push(k);
  });
  return out;
}

export const hasRhythmReason = (p) => (p.reasons || []).some((r) => RHYTHM.test(r));

/** Whether a passage's paragraphs are underlined in Word while ``type`` is the kind of check on show. */
export function passageMarked(type, filter, p) {
  if (type === "paragraphs") return true;
  if (type === "passages") return underlined(filter, p.group);
  return type === "rhythm" && hasRhythmReason(p);
}

/** The small badge on a paragraph in the Paragraphs list. */
export function paraBadge(s, sendsText) {
  if (!s) return { text: "", kind: "" };
  if (s.state === "ready") return s.count ? { text: `${s.count} rewrite${s.count === 1 ? "" : "s"} ready`, kind: "ready" } : { text: "No rewrite: see why", kind: "none" };
  if (s.state === "running") return { text: "Writing…", kind: "busy" };
  if (s.state === "pending") return { text: `In queue (#${(s.ahead || 0) + 1})`, kind: "queue" };
  if (s.state === "on_request") return { text: sendsText ? "Ask Claude" : "Ask for rewrites", kind: "ask" };
  if (s.state === "unavailable") return { text: "Rewriter unavailable", kind: "none" };
  return { text: "", kind: "" };
}
