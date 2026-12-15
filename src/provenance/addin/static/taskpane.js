// The task pane: one view at a time (the list, a passage, a phrase hint, the em-dash preview, Settings), each saying which
// part of the document it reflects. Wording and the maths behind what is shown live in logic.mjs.
import {
  CARD_TITLE, COPY, GROUP_TITLE, MAX_UPLOAD_BYTES, REWRITER_CARDS, alternativeLine, badgeFor, cardKey, colourFor, contextLabel,
  contextWaitText, decisionText, detailsRows, editedVersionOf, groupCounts, isDarkColour, joinSlices, meterModel, moveHash, nearestIndex,
  navList, canStep, cursorAction, patchState, pageOrder, passageStatus, nextMarkedParagraph, noRewriteText, opening, paraHash, passageNowIndexes, phraseLine, pinpointText, positionText, ratioLine, readyToReplace, replaceAllowed,
  replaceHints, replacedText, rescanText, rewriteLabel, rewriteProgress, rewriteEstimate, rewriterChip, scanEstimate, scanStep, scanSummary, sentenceSpan,
  say, shouldFollow, showingWhere, statusLine, TOO_SHORT, stepHint, stepIn, suggestButton, toBase64, underlined, uploadTooLarge, usageLine, visiblePassages,
  waitingProgress, wordDiff, wordText, finalSteps, liveSteps, stepTimesText,
  createAllLabel, noComboText, saveProblem, errorText, passageLoading, paragraphNote, passageNote, replaceStep, wholeResult, whyLine, TYPES, HINT_TYPES, typeCounts, typeCell, startHere, clearedHits, passageMarked, hasRhythmReason, paraBadge, offerDetail, offerLine, passageAsk, passageWait, replaceSetLabel, resumeLabel, runLine, wholeAsk,
} from "./logic.mjs";

const API = location.origin + "/api";
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const VIEWS = ["list", "passage", "phrase", "dashes", "settings"];
const ABOUT_PASSAGES = "A passage is about 300 words that reads like AI text. Within it, the marked paragraphs are the ones driving its "
  + "score; those get suggested rewrites. Lower scores are on this detector only: other detectors may still flag a passage.";

const S = {
  scan: null,            // the last /scan answer
  thresholds: null,      // where the groups are cut, for the meter
  byHash: new Map(),     // paragraph hash -> { passage, para }
  annIds: new Map(),     // paragraph hash -> [annotation ids]
  hashByAnn: new Map(),  // annotation id -> paragraph hash
  sugg: new Map(),       // paragraph hash -> last /suggestions answer (the open passage's paragraphs)
  states: {},            // paragraph hash -> { state, ahead, count, refused } from /suggestion-states
  statesKey: "",
  sendsText: false,      // Claude is the rewriter: text leaves this PC, and only on request
  passageStates: {},     // passage id -> "ready" when the passage has a rewrite of its own to put in
  combining: false,      // the service is still working some of those out
  passageRw: new Map(),  // passage id -> the last /passage-rewrites answer, when it came and what it was for
  passageShown: "",
  compareOpen: new Set(),  // which offers of the open passage show their comparison
  all: null,             // the last /all-status answer and when it came
  runHead: "",
  rwHead: "",
  confirmAll: false,     // the author is reading what Create rewrites for all will do
  dismissed: new Set(),  // paragraph hashes whose underline the author dismissed for now
  filter: "all",
  type: null,            // the kind of check on show: symbols, words, phrases, patterns, paragraphs, passages, rhythm, tables, short
  typePicked: false,     // the author chose one; until then it follows "start here"
  phraseGone: new Set(), // hints that went with a rewrite of their paragraph
  bulk: "symbols",       // the hint kind the change-all preview is for
  readyOnly: false,
  view: "list",
  backFrom: "list",      // the view Settings returns to
  current: null,         // paragraph hash shown in the passage view
  hint: null,            // index into S.phrases shown in the phrase view
  stale: false,          // Word's cursor left the shown paragraph or phrase
  edited: false,         // the shown paragraph was typed into since the scan
  lastOpened: null,      // list item id the list returns focus to
  listScroll: 0,
  cardShown: "",
  annotations: false,    // Word supports critique annotations (WordApi 1.7)
  polling: null,
  ticker: null,
  rw: null,              // last /progress answer and when it came
  phrases: [],
  paragraphs: [],        // the paragraph texts sent with the last scan
  phraseAnn: new Map(),  // annotation id -> index into S.phrases
  phraseDismissed: new Set(),
  phraseDone: new Set(),
  contextJobs: new Map(),  // phrase index -> in-context versions job id
  busy: false,           // a change to the document is being made: Word events wait
  scanning: false,
  scanCount: 0,
  sensitivity: "balanced",
  settings: null,
  models: null,
  selfSelect: 0,
  fetched: new Set(),    // kept for moveHash, which carries it with a paragraph's new text
};

// ------------------------------------------------------------------ service calls

async function api(path, body) {
  const res = await fetch(API + path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (res.status === 204) return null;
  let data = {};
  try { data = await res.json(); } catch { /* empty */ }
  if (!res.ok) {
    const err = new Error(res.status === 410 ? COPY.expired : data.error || `The service answered ${res.status}.`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

const plainError = (e) => (String(e?.message).includes("Failed to fetch") ? COPY.serviceDown : errorText(e));

// ------------------------------------------------------------------ views

function showView(name, { focus = true } = {}) {
  if (S.view === "list" && name !== "list") S.listScroll = window.scrollY;
  if (name === "settings" && S.view !== "settings") S.backFrom = S.view;
  S.view = name;
  for (const v of VIEWS) $(`view-${v}`).hidden = v !== name;
  $("list-head").hidden = name !== "list";
  $("nav").hidden = !(name === "passage" || name === "phrase");
  if (name !== "list") window.scrollTo(0, 0);
  if (focus) $(`h-${name}`)?.focus({ preventScroll: true });
}

/** A message where the action happened: the view's own line, read out by screen readers. */
function viewMessage(view, text, kind = "muted", extra = "") {
  const m = $(`msg-${view}`);
  if (!m) return;
  m.className = `msg ${kind}`;
  m.innerHTML = esc(text) + extra;
  if (text || extra) m.scrollIntoView({ block: "nearest" });
}
const clearMessage = (view) => viewMessage(view, "");

/** After an action re-drew the card that held the focused button: focus its one next step, else the view's heading. */
function settleFocus(view) {
  ($(`msg-${view}`)?.querySelector(".next-step button") || $(`h-${view}`))?.focus();
}

function backToList() {
  showView("list", { focus: false });
  renderAll();
  window.scrollTo(0, S.listScroll);
  const item = S.lastOpened != null && document.querySelector(`#items [data-id="${CSS.escape(String(S.lastOpened))}"]`);
  (item || $("h-list")).focus({ preventScroll: true });
}

// ------------------------------------------------------------------ the bar on top

/** Screen readers hear real changes only (a step of a scan, "3 of 9 ready", an error), never a clock ticking. */
function announce(text) {
  if ($("announce").textContent !== text) $("announce").textContent = text;
}

function setSummary(text, kind = "muted", html = false) {
  const el = $("summary");
  el.className = kind;
  if (html) el.innerHTML = text; else { el.textContent = text; announce(text); }
}

function setBar(id, percent) {
  const bar = $(id);
  bar.hidden = percent == null;
  if (percent != null) bar.firstElementChild.style.width = `${Math.min(100, Math.max(0, percent))}%`;
}

function renderChip() {
  const chip = $("chip");
  chip.textContent = rewriterChip(S.settings);
  chip.classList.toggle("claude", !!S.settings?.claude_opt_in);
}

/** The document's path now. ``document.url`` can still be empty after a new document is first saved, so ask Word. */
function docUrl() {
  const doc = Office.context.document;
  if (!doc.getFilePropertiesAsync) return Promise.resolve(doc.url || "");  // the Markdown check page
  return new Promise((done) => doc.getFilePropertiesAsync((r) => done((r.status === Office.AsyncResultStatus.Succeeded && r.value.url) || doc.url || "")));
}

/** True, after saying why under ``view``, when an action cannot be recorded against the file yet. */
async function blockedUnsaved(view, saveText) {
  const why = saveProblem(await docUrl(), S.scanPath, saveText);
  if (!why) return false;
  await updateSaveBanner();
  viewMessage(view, why, "error");
  return true;
}

async function updateSaveBanner() {
  const unsaved = !(await docUrl());
  $("save-banner").hidden = !unsaved;
  $("save-banner").textContent = unsaved ? COPY.saveFirst : "";
}

function applyTheme() {
  const dark = isDarkColour(Office.context.officeTheme?.bodyBackgroundColor);
  document.documentElement.classList.toggle("dark", dark ?? matchMedia("(prefers-color-scheme: dark)").matches);
}

/** Beside the Scan button: how long each finished step of this scan took. */
function showStepTimes(seconds) {
  $("step-times").replaceChildren(...stepTimesText(seconds).map((t) => Object.assign(document.createElement("span"), { textContent: t })));
}

function watchScan(began) {
  // Polls the service once a second while a scan runs; returns a function that stops it.
  const sentAt = Date.now();
  let stopped = false;
  const show = ({ head, detail }) => { setSummary(`<b>${esc(head)}</b> ${esc(detail)}`, "progress-msg", true); announce(head); };
  const tick = async () => {
    let sp = null;
    try { sp = await api("/scan-progress"); } catch { /* the next tick tries again */ }
    if (stopped) return;
    if (!sp || !["reading", "scoring", "pinpointing", "finishing"].includes(sp.phase)) {
      show(scanStep(null, null, (Date.now() - sentAt) / 1000, !S.scanCount));
      return setBar("scan-bar", 0);
    }
    const est = scanEstimate(sp);
    show(scanStep(sp, est, 0, !S.scanCount));
    setBar("scan-bar", est.percent);
    const over = liveSteps(sp, (Date.now() - began) / 1000, !S.scanCount);
    if (over.length) showStepTimes(over);
  };
  const timer = setInterval(tick, 1000);
  tick();
  return () => { stopped = true; clearInterval(timer); setBar("scan-bar", null); };
}

function renderRewriteTimer() {
  const runSpoke = renderRun();
  if (!S.rw) return;
  const { p, at } = S.rw;
  const done = p.ready >= p.total;
  const dt = done ? 0 : (Date.now() - at) / 1000;
  const now = { ...p, elapsed: p.elapsed == null ? null : p.elapsed + dt, running_for: p.running_for == null ? null : p.running_for + dt };
  const r = rewriteProgress(now);
  const el = $("rw-line");
  const running = S.all?.run.state === "running";  // a Create rewrites for all run says all of this itself
  el.hidden = !r || running;
  if (!r || running) return setBar("rewrite-bar", null);
  el.className = r.done ? "muted" : "progress-msg";
  el.innerHTML = r.done ? esc(r.detail) : `<b>${esc(r.head)}</b> <span class="muted">${esc(r.detail)}</span>`;
  const head = r.done ? r.detail : r.head;
  // once each, and never over the run's line in the same pass: a screen reader would hear only the last of the two
  if (head !== S.rwHead) { S.rwHead = head; if (!runSpoke) announce(head); }
  setBar("rewrite-bar", done ? null : rewriteEstimate(now).percent);
}

// ------------------------------------------------------------------ reading the document

function readFileBytes() {
  return new Promise((resolve, reject) => {
    Office.context.document.getFileAsync(Office.FileType.Compressed, { sliceSize: 4 * 1024 * 1024 }, (r) => {
      if (r.status !== Office.AsyncResultStatus.Succeeded) return reject(new Error(r.error.message));
      const file = r.value;
      const slices = [];
      const next = (i) => {
        if (i >= file.sliceCount) {
          file.closeAsync();
          return resolve(joinSlices(slices));
        }
        file.getSliceAsync(i, (s) => {
          if (s.status !== Office.AsyncResultStatus.Succeeded) { file.closeAsync(); return reject(new Error(s.error.message)); }
          slices.push(new Uint8Array(s.value.data));
          next(i + 1);
        });
      };
      next(0);
    });
  });
}

async function readParagraphs() {
  return Word.run(async (ctx) => {
    const ps = ctx.document.body.paragraphs;
    ps.load("items/text");
    await ctx.sync();
    return ps.items.map((p) => wordText(p.text));
  });
}

// ------------------------------------------------------------------ finding a paragraph in Word

async function locate(items, entry) {
  const want = entry.para.hash;
  const at = items[entry.para.word_index];
  if (at && (await paraHash(at.text)) === want) return at;
  // the document moved since the scan: take the copy of this text nearest to where it was, never just the first
  const hashes = await Promise.all(items.map((p) => paraHash(p.text)));
  const i = nearestIndex(hashes, want, entry.para.word_index);
  if (i < 0) return null;
  entry.para.word_index = i;
  return items[i];
}

/** The passage as it is in Word now, from one read of the document: each paragraph's place and its text by position,
 * which every change sends so the service grades it against what is really there. */
async function readPassage(ctx, passage) {
  const ps = ctx.document.body.paragraphs;
  ps.load("items/text");
  await ctx.sync();
  const texts = ps.items.map((p) => wordText(p.text));
  const hashes = await Promise.all(texts.map(paraHash));
  const at = passageNowIndexes(passage, hashes, texts, S.paragraphs);
  if (!at) throw new Error(say(COPY.paragraphsMoved));
  return { items: ps.items, at, now: Object.fromEntries(Object.entries(at).map(([pos, i]) => [pos, texts[i]])) };
}

async function findParagraph(ctx, entry) {
  const ps = ctx.document.body.paragraphs;
  ps.load("items/text");
  await ctx.sync();
  return locate(ps.items, entry);
}

/** Select in Word, without the selection change pulling the pane elsewhere. */
async function selectInWord(pick) {
  S.selfSelect = Date.now();
  await Word.run(async (ctx) => {
    const r = await pick(ctx);
    if (!r) return;
    r.select();
    await ctx.sync();
  }).catch(() => {});
}

// The whole paragraph the pane shows is selected, so Word's highlight and the Showing box agree.
const selectParagraph = (entry) => selectInWord((ctx) => findParagraph(ctx, entry));

// ------------------------------------------------------------------ underlines

async function removeMarks(hashes) {
  if (!S.annotations) return;
  const ids = hashes.flatMap((h) => S.annIds.get(h) || []);
  if (!ids.length) return;
  await Word.run(async (ctx) => {
    for (const id of ids) ctx.document.getAnnotationById(id).delete();
    await ctx.sync().catch(() => {});
  });
  for (const h of hashes) {
    for (const id of S.annIds.get(h) || []) S.hashByAnn.delete(id);
    S.annIds.delete(h);
  }
}

async function mark(hashes) {
  if (!S.annotations) return;
  hashes = hashes.filter((h) => S.byHash.has(h) && !S.dismissed.has(h));
  await removeMarks(hashes);
  if (!hashes.length) return;
  await Word.run(async (ctx) => {
    const ps = ctx.document.body.paragraphs;
    ps.load("items/text");
    await ctx.sync();
    const pending = [];
    for (const h of hashes) {
      const entry = S.byHash.get(h);
      const { passage } = entry;
      if (!(passage.group in GROUP_TITLE)) continue;
      if (entry.para.key === false) continue;  // part of the passage, but not what drives its score
      if (entry.para.replaced) continue;       // already swapped for a suggestion
      if (passage.decision) continue;          // the author answered for this passage: kept or declared
      if (!passageMarked(S.type, S.filter, passage)) continue;  // only the kind of check on show is underlined
      const p = await locate(ps.items, entry);
      if (!p) continue;  // its text changed in Word since the scan: no mark rather than a wrong one
      const result = p.insertAnnotations({
        critiques: [{
          colorScheme: colourFor(passage.group), start: 0, length: p.text.length,
          popupOptions: { brandingTextResourceId: "Card.Brand", subtitleResourceId: "Card.Subtitle", titleResourceId: CARD_TITLE[passage.group],
            suggestions: [] },  // changes are made only in the pane, where the target is named
        }],
      });
      pending.push([h, result]);
    }
    await ctx.sync();
    for (const [h, result] of pending) {
      const ids = result.value || [];
      S.annIds.set(h, ids);
      for (const id of ids) S.hashByAnn.set(id, h);
    }
  });
}

let remarking = Promise.resolve();  // one swap at a time, so quick clicks cannot leave two sets of underlines
function remark() {
  remarking = remarking.then(async () => {
    await removeMarks([...S.annIds.keys()]);
    await removePhraseMarks();
    await mark([...S.byHash.keys()]);
    await markPhrases();
  }).catch((e) => viewMessage("list", `Underlines could not be updated: ${e.message}`, "warning"));
  return remarking;
}

async function clearAllMarks(view) {
  await removeMarks([...S.annIds.keys()]);
  await removePhraseMarks();
  viewMessage(view, say("Underlines removed from the document. Choose a tab in the list to show them again."));
}

// ------------------------------------------------------------------ scanning

async function scan() {
  if (S.scanning) return;
  S.scanning = true;
  $("scan").disabled = true;
  $("try-again").hidden = true;
  updateSaveBanner();
  showStepTimes([]);
  try {
    const began = Date.now(), first = !S.scanCount;
    const [bytes, paragraphs] = await Promise.all([readFileBytes(), readParagraphs()]);
    if (uploadTooLarge(bytes.length)) {
      setSummary(`This document is ${(bytes.length / 1048576).toFixed(0)} MB; the add-in can send up to about ${MAX_UPLOAD_BYTES / 1048576} MB. Split it into parts and scan each.`, "error");
      return;
    }
    const stopWatching = watchScan(began);
    let out;
    const scanPath = await docUrl();
    try {
      out = await api("/scan", { docx_b64: toBase64(bytes), paragraphs, sensitivity: S.sensitivity, doc_path: scanPath });
    } finally {
      stopWatching();
    }
    const answered = (Date.now() - began) / 1000;
    if (out.timings) showStepTimes(finalSteps(answered, 0, out.timings, first).slice(0, -1));  // the last step is still going
    await removeMarks([...S.annIds.keys()]);
    await removePhraseMarks();
    S.scan = out;
    S.scanPath = scanPath;
    S.thresholds = out.thresholds || { strong: Math.max(out.threshold, 0.95), flag: out.threshold, weak: out.threshold / 2 };
    S.phrases = out.phrases || [];
    S.paragraphs = paragraphs;
    S.sendsText = !!out.rewrites_on_request;
    for (const m of [S.byHash, S.sugg, S.dismissed, S.phraseDismissed, S.phraseDone, S.phraseGone, S.contextJobs, S.passageRw]) m.clear();
    S.passageStates = {}; S.combining = false; S.all = null; S.confirmAll = false; S.rwHead = "";
    renderRun();
    S.states = {}; S.statesKey = ""; S.current = null; S.hint = null;
    for (const passage of out.passages) {
      passage.first_score = passage.score;  // where it started, so the meter can show what the author's changes did
      passage.first_group = passage.group;
      for (const para of passage.paragraphs) S.byHash.set(para.hash, { passage, para });
    }
    showView("list", { focus: false });
    renderAll();
    await mark([...S.byHash.keys()]);
    await markPhrases();
    if (out.timings) showStepTimes(finalSteps(answered, (Date.now() - began) / 1000 - answered, out.timings, first));
    S.scanCount += 1;
    const when = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    const short = tooShort();
    setSummary(statusLine(out.passages.length, S.phrases.length, when, short));
    $("scan-note").textContent = scanSummary(out.passages, (Date.now() - began) / 1000, S.scanCount, out.rewrites_on_request, short)
      + (S.annotations ? "" : " Underlines need a newer Word; use this list instead.")
      + (globalThis.PROVENANCE_PAGE && out.words_scored ? ` ${out.words_scored.toLocaleString()} words checked.` : "");
    $("scan").textContent = "Rescan";
    startPolling();
  } catch (e) {
    setSummary(plainError(e), "error");
    $("try-again").hidden = !String(e?.message).includes("Failed to fetch");
  } finally {
    S.scanning = false;
    $("scan").disabled = false;
  }
}

// ------------------------------------------------------------------ list view

/** On the check page a short file is common: say so, rather than let it read as clear. */
const tooShort = () => !!globalThis.PROVENANCE_PAGE && S.scan?.words_scored === 0;

const hintKind = (hit) => (HINT_TYPES.includes(hit.kind) ? hit.kind : "phrases");
const countsNow = () => typeCounts({ phrases: S.phrases, done: S.phraseDone, dismissed: S.phraseDismissed, gone: S.phraseGone,
  passages: S.scan?.passages || [], states: S.states, passageStates: S.passageStates, dismissedParas: S.dismissed,
  tables: S.scan?.tables || [], short: S.scan?.short || [] });
const SCORED_TYPES = ["paragraphs", "passages", "rhythm"];
const GROUPS = [["Quick hints: a click each", ["symbols", "words", "phrases", "patterns"]], ["Scored findings: rewrites work in the background", ["paragraphs", "passages", "rhythm"]], ["Notes", ["tables", "short"]]];

/** The summary at the top: each kind of check, how much is left, and what is working; one is on show at a time. */
function renderTypes(counts) {
  const start = startHere(counts), edited = S.phraseDone.size > 0;
  const cell = (id) => {
    const c = typeCell(id, counts[id], { edited });
    return `<button class="type ${c.state}" data-type="${id}" aria-pressed="${id === S.type}"><b>${esc(c.label)}</b><span class="main">${esc(c.main)}</span>${c.sub ? `<small>${esc(c.sub)}</small>` : ""}${id === start ? `<em class="start">start here</em>` : ""}</button>`;
  };
  $("types").hidden = false;
  $("types").innerHTML = GROUPS.map(([title, ids]) => `<div class="group-label">${esc(title)}</div><div class="cells">${ids.map(cell).join("")}</div>`).join("");
}

function renderAll() {
  const out = S.scan;
  if (!out) return;
  const c = groupCounts(out.passages, out.tables);
  const counts = countsNow();
  if (!S.typePicked || !counts[S.type]) S.type = startHere(counts) || "passages";
  $("welcome").hidden = true;
  renderTypes(counts);
  $("filters").hidden = !SCORED_TYPES.includes(S.type);
  $("tabs").hidden = S.type !== "passages";
  $("count-all").textContent = out.passages.length;
  for (const g of ["strong", "mild", "weak"]) $(`count-${g}`).textContent = c[g];
  for (const b of document.querySelectorAll("#tabs .tab")) b.setAttribute("aria-pressed", String(b.dataset.group === S.filter));
  const ready = out.passages.filter((p) => readyToReplace(p, S.states, S.dismissed, S.passageStates)).length;
  $("ready-count").textContent = ready;
  $("ready-only").checked = S.readyOnly;
  renderList();
  const notes = [];
  const um = out.unmatched || [];
  if (um.length) notes.push(`<p>${um.length} paragraph${um.length === 1 ? "" : "s"} could not be underlined: ${um.length === 1 ? "its" : "their"} ${say("text differs in Word")}. `
    + um.slice(0, 3).map((u) => `"${esc(u.excerpt)}…"`).join("; ") + "</p>");
  notes.push(`<details class="info-tip"><summary>(i) About passages</summary><p>${esc(ABOUT_PASSAGES)}</p></details>`);
  notes.push(`<button id="clear-marks">${say("Remove all underlines from the document")}</button>`);
  $("list-notes").innerHTML = notes.join("");
}

function phraseContext(hit) {
  const text = S.paragraphs[hit.word_index] || "";
  const [s, e] = sentenceSpan(text, hit.start, hit.start + hit.length);
  return `${s > 0 ? "…" : ""}${esc(text.slice(s, hit.start))}<span class="phrase-hit">${esc(text.slice(hit.start, hit.start + hit.length))}</span>`
    + `${esc(text.slice(hit.start + hit.length, e))}${e < text.length ? "…" : ""}`;
}

const firstMarked = (p) => p.paragraphs.find((x) => x.key !== false && !x.replaced && !S.dismissed.has(x.hash))
  || p.paragraphs.find((x) => x.key !== false) || p.paragraphs[0];
const groupName = (p) => (badgeFor(p, {}, new Set()).text === "Clear" ? "Clear" : GROUP_TITLE[p.group] || "Clear");
const listOpts = () => ({ filter: S.type === "passages" ? S.filter : "all", readyOnly: S.readyOnly });
const listPassages = () => visiblePassages(S.scan?.passages || [], listOpts(), S.states, S.dismissed, S.passageStates);
// Next and "n of N" keep the passage on screen in the order even when the filter no longer lists it
const navPassages = () => navList(S.scan?.passages || [], listOpts(), S.states, S.dismissed, S.byHash.get(S.current)?.passage.id, S.passageStates);
const hintGone = () => new Set([...[...S.phraseDismissed].filter((k) => !S.phraseDone.has(k)), ...S.phraseGone]);

function hintListHtml(kind) {
  const gone = hintGone();
  const mine = S.phrases.map((hit, k) => [hit, k]).filter(([hit, k]) => hintKind(hit) === kind && !gone.has(k));
  const bulk = bulkKeys(kind).length;
  const items = mine.map(([hit, k]) => `<button class="item phrases${S.phraseDone.has(k) ? " done" : ""}" data-phrase="${k}" data-id="h${k}">
      <span class="meta">${S.phraseDone.has(k) ? "Changed · " : ""}${esc(phraseLine(hit))}</span><span class="excerpt">${phraseContext(hit)}</span></button>`).join("");
  const found = S.phrases.filter((hit) => hintKind(hit) === kind).length;
  const none = S.scan.phrases_ready === false ? esc(COPY.phrasesNotReady) : found ? "All of these are dealt with." : "None of this kind found.";
  return (bulk ? `<button id="fix-all" data-kind="${kind}">${esc(bulkLabel(kind, bulk))}</button>` : "") + (items || `<p class="muted">${none}</p>`);
}

function paragraphListHtml() {
  const rows = [];
  for (const p of pageOrder(S.scan.passages)) {
    if (!["strong", "mild", "weak"].includes(p.first_group) && !["strong", "mild", "weak"].includes(p.group)) continue;
    if (passageStatus(p, S.dismissed) !== "left") continue;
    const keyed = p.paragraphs.filter((x) => x.key !== false);
    keyed.forEach((x) => {
      if (x.replaced || S.dismissed.has(x.hash)) return;
      const b = paraBadge(S.states[x.hash], S.sendsText);
      if (S.readyOnly && b.kind !== "ready") return;
      rows.push(`<button class="item ${esc(p.group)}" data-id="${esc(p.id)}:${esc(x.hash)}" data-hash="${esc(x.hash)}" data-how="para">
        <span class="meta"><span class="dot ${esc(p.group)}" aria-hidden="true"></span>Paragraph ${keyed.indexOf(x) + 1} of ${keyed.length}${p.section ? " · " + esc(p.section) : ""}</span>
        <span class="excerpt">"${esc(opening(x.text, 140))}"</span>${b.text ? `<span class="badge ${esc(b.kind)}">${esc(b.text)}</span>` : ""}</button>`);
    });
  }
  return rows.join("") || `<p class="muted">${S.readyOnly ? "No rewrites are ready yet." : "No paragraphs left to deal with."}</p>`;
}

function passageListHtml(type) {
  const list = listPassages().filter((p) => type !== "rhythm" || hasRhythmReason(p));
  return list.map((p) => {
    const first = firstMarked(p);
    const b = badgeFor(p, S.states, S.dismissed, S.sendsText, S.passageStates);
    const name = groupName(p);
    const cls = name === "Clear" ? "clear" : p.group;
    return `<button class="item ${esc(cls)}" data-id="${esc(p.id)}" data-hash="${esc(first?.hash || "")}" data-how="passage">
      <span class="meta"><span class="dot ${esc(cls)}" aria-hidden="true"></span>${esc(name)}${p.section ? " · " + esc(p.section) : ""}</span>
      <span class="excerpt">${first ? `"${esc(opening(first.text, 140))}"` : say("(could not be found in Word)")}</span>
      ${b.text ? `<span class="badge ${esc(b.kind)}">${esc(b.text)}</span>` : ""}</button>`;
  }).join("") || `<p class="muted">${!S.scan.passages.length ? (tooShort() ? TOO_SHORT : "Nothing flagged.") : S.readyOnly ? "No rewrites are ready yet in this group." : "Nothing in this group."}</p>`;
}

function noteListHtml(type) {
  const rows = type === "tables" ? S.scan.tables || [] : S.scan.short || [];
  const row = (r, i) => {
    const body = `<span class="meta">${type === "tables" ? "Table" : "Short stretch"}${r.section ? " · " + esc(r.section) : ""} · ${esc(r.words)} words</span>
      <span class="excerpt">${r.word_index == null ? say("(could not be found in Word)") : `"${esc(opening(r.excerpt || "", 140))}"`}</span>`;
    return r.word_index == null ? `<div class="item note">${body}</div>` : `<button class="item note" data-note="${type}" data-i="${i}" data-id="n-${type}-${i}">${body}</button>`;
  };
  const intro = type === "tables" ? COPY.tables(rows.length) : "These stretches were too short to score, so they are not flagged either way. Click one to see it in the document.";
  return rows.length ? `<p class="muted">${esc(intro)}</p>${rows.map(row).join("")}` : `<p class="muted">None found.</p>`;
}

/** Select a table passage or a short stretch in the document. */
async function selectNote(type, i) {
  const r = (type === "tables" ? S.scan.tables : S.scan.short)?.[i];
  if (!r || r.word_index == null) return;
  clearMessage("list");
  await selectInWord(async (ctx) => {
    const ps = ctx.document.body.paragraphs;
    ps.load("items/text");
    await ctx.sync();
    const at = nearestIndex(await Promise.all(ps.items.map((p) => paraHash(p.text))), r.hash, r.word_index);
    return at < 0 ? null : ps.items[at].getRange("Whole");
  });
  viewMessage("list", say("Selected in the document."), "muted");
}

function renderList() {
  if (!S.scan) return;
  const focused = document.activeElement?.closest?.("#items [data-id]")?.dataset.id;
  const t = S.type;
  $("items").innerHTML = HINT_TYPES.includes(t) ? hintListHtml(t) : t === "paragraphs" ? paragraphListHtml()
    : t === "passages" || t === "rhythm" ? passageListHtml(t) : noteListHtml(t);
  if (focused) document.querySelector(`#items [data-id="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });  // polling redraws keep focus
}

// ------------------------------------------------------------------ the nav row (passage and phrase views)

function renderNav() {
  if (S.view === "passage" && S.current) {
    const id = S.byHash.get(S.current)?.passage.id;
    const list = navPassages();
    $("pos").textContent = positionText(list, id);
    $("next").textContent = "Next >";
    $("next").disabled = !canStep(list, id, 1, S.busy);
  } else if (S.view === "phrase" && S.hint != null) {
    const gone = hintGone();
    const ks = S.phrases.map((_, k) => k).filter((k) => !gone.has(k)).map((k) => ({ id: k }));
    $("pos").textContent = positionText(ks, S.hint);
    $("next").textContent = "Next hint >";
    $("next").disabled = S.busy || stepHint(S.phrases, S.hint, 1, gone) == null;
  }
}

async function goNext() {
  if (S.view === "passage") {
    const next = stepIn(navPassages(), S.byHash.get(S.current)?.passage.id, 1);
    if (next) await openPassage(firstMarked(next).hash, { select: true });
  } else if (S.view === "phrase") {
    const k = stepHint(S.phrases, S.hint, 1, hintGone());
    if (k != null) await openHint(k, { select: true });
  }
}

// ------------------------------------------------------------------ passage view

async function openPassage(hash, { select = false, how = null } = {}) {
  const entry = S.byHash.get(hash);
  if (!entry) return;
  if (S.lastOpened !== entry.passage.id) S.how = "para";  // another passage starts on its paragraph
  if (how) S.how = how;
  S.current = hash;
  S.hint = null;
  S.lastOpened = entry.passage.id;
  S.stale = false;
  S.edited = false;
  S.passageRw.delete(entry.passage.id);  // looked at afresh each time it is opened
  S.compareOpen.clear();
  clearMessage("passage");
  showView("passage", { focus: false });
  renderNav();
  renderPassage();
  $("h-passage").focus({ preventScroll: true });
  if (select) await selectParagraph(entry);
  await refreshSuggestion(hash, true);
  if (S.sugg.get(hash)?.state === "pending") {  // the paragraph the author is looking at goes to the front of the queue
    try { await api("/prioritise", { scan_id: S.scan.scan_id, hash, leaves_pc: !!S.sugg.get(hash)?.sends_text }); await refreshSuggestion(hash, true); }
    catch { /* the queue still gets to it */ }
  }
}

const RESCAN_BUTTON = `<button data-rescan>Scan this passage again</button>`;

function renderShowing() {
  const entry = S.byHash.get(S.current);
  const box = $("p-showing");
  if (!entry) { box.innerHTML = ""; return; }
  const { passage, para } = entry;
  const i = passage.paragraphs.findIndex((x) => x.hash === para.hash);
  const prev = passage.paragraphs[i - 1], next = passage.paragraphs[i + 1];
  box.className = `showing${S.edited ? " edited" : S.stale ? " stale" : ""}`;
  box.innerHTML = `<div class="label">${say("Showing in Word")}</div>
    <div class="where">${esc(showingWhere(passage, para.hash))}${para.replaced ? " · replaced" : para.key === false ? "" : " · marked"}</div>
    <blockquote>"${esc(opening(para.text))}"</blockquote>
    ${S.edited ? `<p class="note">${esc(COPY.editedParagraph)}</p><div class="actions">${RESCAN_BUTTON}</div>`
      : S.stale ? `<p class="note">${esc(COPY.leftParagraph)}</p>` : ""}
    <div class="actions">
      ${prev ? `<button data-go="${esc(prev.hash)}">&lt; Previous paragraph</button>` : ""}
      ${next ? `<button data-go="${esc(next.hash)}">Next paragraph &gt;</button>` : ""}
      <button class="link" data-show>${say("Show it in Word")}</button></div>`;
}

function meterHtml(m) {
  const at = Math.round(m.position * 100);
  return `<div class="meter">
    <div class="track" role="meter" aria-label="How much this passage reads like AI text" aria-valuemin="0" aria-valuemax="100"
      aria-valuenow="${at}" aria-valuetext="${esc(m.valueText)}"><div class="line" title="The flag line"></div><div class="marker" style="left:${at}%"></div></div>
    <div class="scale" aria-hidden="true"><span class="s">Strong</span><span class="m">Mild</span><span class="c">Clear</span></div>
    ${m.label.includes(":") ? `<div class="zone">${esc(m.label)}</div>` : ""}</div>
    ${m.changes ? `<p class="changes">${esc(m.changes)}</p>` : ""}`;
}

// ------------------------------------------------------------------ rewrites for this passage

/** A passage of several paragraphs still waiting for the author gets rewrites of its own. */
const hasPassageSection = (p) => p.paragraphs.length > 1 && !p.decision && groupName(p) !== "Clear";
const dismissedIn = (p) => p.paragraphs.map((x) => x.hash).filter((h) => S.dismissed.has(h));
// what an answer was asked for: after a Replace, a rescan, a word swap or a Dismiss it is for other text
const passageSig = (p) => JSON.stringify([p.paragraphs.map((x) => x.hash), dismissedIn(p), p.score]);
const waitingStates = ["pending", "running"];
const paragraphNumber = (passage) => (pos) => passage.paragraphs.findIndex((x) => x.pos === pos) + 1;

function offerHtml(source, offer, passage) {
  const whole = source === "whole", open = S.compareOpen.has(source);
  return `<div class="offer"><b>${esc(offerLine(offer, passage.paragraphs.length, whole))}</b>
    <div class="muted">${esc(offerDetail(offer, passage.score, paragraphNumber(passage)))}</div>
    <div class="actions"><button class="primary" data-replace-set="${source}"${S.edited ? " disabled" : ""}>${esc(replaceSetLabel(offer.paragraphs.length))}</button>
      <button class="link" data-compare-set="${source}" aria-pressed="${open}">${open ? "Hide comparison" : "Compare"}</button></div>
    <div class="compare"${open ? "" : " hidden"}>${open ? compareHtml(offer, passage) : ""}</div>
    <div class="caveat">Lower on this detector only.</div></div>`;
}

function diffHtml(before, after) {
  return wordDiff(before, after)
    .map((d) => (d.op === "same" ? esc(d.text) : `<${d.op === "del" ? "del" : "ins"}>${esc(d.text)}</${d.op === "del" ? "del" : "ins"}>`)).join("");
}

function compareHtml(offer, passage) {
  const number = paragraphNumber(passage);
  return offer.paragraphs.map((c) => `<b>¶${number(c.pos)}</b>
    <div class="text">${diffHtml(passage.paragraphs.find((x) => x.pos === c.pos).text, c.text)}</div>`).join("");
}

const waitBox = (id, what) => `<div class="waiting" id="${id}"><b></b> <span></span><div class="bar" id="${id}-bar" hidden><div></div></div>
  <button data-move="${what}" hidden></button></div>`;
/** The jump-the-queue button of a wait box: shown only while something else is ahead. */
function showMove(box, label) {
  const button = box.querySelector("[data-move]");
  button.hidden = !label;
  button.textContent = label || "";
}
const askHtml = (id, a, primary) => `<button id="${id}"${primary ? ' class="primary"' : ""}>${esc(a.label)}</button><p class="muted ask-note">${esc(a.note)}</p>`;

/** What the passage section says while it has no answer for this passage. */
function loadingText(passage) {
  const l = S.passageLoad?.id === passage.id ? S.passageLoad : null;
  return passageLoading(l ? (Date.now() - l.since) / 1000 : 0, l?.error || "");
}

function passageHtml(passage) {
  const got = S.passageRw.get(passage.id);
  if (!got || got.sig !== passageSig(passage)) return `<p class="muted" id="pr-loading">${esc(loadingText(passage))}</p>`;
  const pr = got.pr, w = pr.whole;
  const wholeWaiting = waitingStates.includes(w?.state);
  let html = "";
  if (pr.combo) html += offerHtml("combo", pr.combo, passage);
  else if (pr.total && pr.written === pr.total && !w?.offer && !wholeWaiting) html += `<p class="muted">${esc(noComboText())}</p>`;
  if (pr.busy) html += waitBox("pr-wait", "passage");
  if (pr.to_write.length) html += askHtml("ask-passage", passageAsk(pr), true);
  if (wholeWaiting) return html + waitBox("pw-wait", "whole");
  if (w?.offer) return html + offerHtml("whole", w.offer, passage);
  if (w?.reason) html += `<p class="${w.state === "unavailable" ? "error" : "info result"}">${esc(wholeResult(w))}</p>`;
  const a = wholeAsk(pr, passage.paragraphs.length);
  return html + askHtml("ask-whole", a, a.primary);
}

/** The parts of an answer the section shows: it is redrawn only when one changes, so focus and messages survive polls. */
function passageKey(passage) {
  const got = S.passageRw.get(passage.id);
  if (!got) return "";
  const { busy: b, whole: w, ...pr } = got.pr;
  return JSON.stringify([got.sig, pr.written, pr.total, pr.to_write, pr.combo, pr.sends_text, pr.seconds_per_paragraph, pr.whole_seconds,
    !!b, w?.state, w?.reason, w?.offer, S.edited]);
}

/** The passage's clocks and bars: text only, so focus stays put. */
function tickPassage() {
  const entry = S.byHash.get(S.current);
  const got = entry && S.passageRw.get(entry.passage.id);
  if ($("pr-loading") && entry && S.view === "passage") { $("pr-loading").textContent = loadingText(entry.passage); return; }
  if (!got || S.view !== "passage" || (!$("pr-wait") && !$("pw-wait"))) { clearInterval(S.passageTicker); return; }
  const dt = (Date.now() - got.at) / 1000;
  const { pr } = got;
  const show = (id, w) => {
    const box = $(id);
    box.querySelector("b").textContent = w.head;
    box.querySelector("span").textContent = w.detail;
    setBar(`${id}-bar`, w.percent);
    showMove(box, w.move);
  };
  if ($("pr-wait") && pr.busy) show("pr-wait", passageWait(pr.busy, pr.written, pr.total, dt, pr.sends_text));
  if ($("pw-wait") && pr.whole) {
    show("pw-wait", waitingProgress({ ...pr.whole, seconds_per_paragraph: pr.whole_seconds, sends_text: pr.sends_text }, dt, "Rewriting the whole passage in one go"));
  }
}

function startPassageTicker() {
  clearInterval(S.passageTicker);
  if ($("pr-loading") || $("pr-wait") || $("pw-wait")) { S.passageTicker = setInterval(tickPassage, 1000); tickPassage(); }
}

function drawPassage(passage) {
  const card = $("pr-card");
  if (!card) return;
  const note = $("note-passage");
  if (note) note.textContent = howNote("passage", passage);
  const key = passageKey(passage);
  if (key !== S.passageShown) {
    const had = card.contains(document.activeElement) ? document.activeElement : null;
    const again = had && (had.id ? `#${had.id}` : had.dataset.move ? `[data-move="${had.dataset.move}"]` : had.dataset.replaceSet ? `[data-replace-set="${had.dataset.replaceSet}"]` : `[data-compare-set="${had.dataset.compareSet}"]`);
    card.innerHTML = passageHtml(passage);
    S.passageShown = key;
    if (had) (card.querySelector(again) || $("h-passage")).focus({ preventScroll: true });
  }
  startPassageTicker();
}

/** Ask the service about the open passage's own rewrites, and again every 5 seconds while some are being written. */
async function refreshPassage() {
  clearTimeout(S.passageTimer);
  const entry = S.byHash.get(S.current);
  if (!S.scan || !entry || !hasPassageSection(entry.passage)) return;
  const { passage } = entry;
  const sig = passageSig(passage), set = dismissedIn(passage);
  let again = false;
  if (S.passageLoad?.id !== passage.id) S.passageLoad = { id: passage.id, since: Date.now(), error: "" };
  try {
    const pr = await api(`/passage-rewrites?scan_id=${encodeURIComponent(S.scan.scan_id)}&passage_id=${encodeURIComponent(passage.id)}`
      + (set.length ? `&dismissed=${set.join(",")}` : ""));
    S.passageRw.set(passage.id, { pr, sig, at: Date.now() });
    S.passageLoad = null;
    S.sendsText = !!pr.sends_text;
    again = !!pr.busy || waitingStates.includes(pr.whole?.state);
  } catch (e) {
    if (e.status === 410) { viewMessage("passage", COPY.expired, "error"); return; }
    if (S.passageLoad) S.passageLoad.error = plainError(e);
    again = true;
  }
  if (S.view !== "passage" || S.byHash.get(S.current)?.passage !== passage) return;
  if (!S.busy) drawPassage(passage);  // not over a write in flight
  if (S.busy || passageSig(passage) !== sig) again = true;  // this answer was not shown, or is already out of date
  clearTimeout(S.passageTimer);
  if (again) S.passageTimer = setTimeout(refreshPassage, 5000);
}

async function askPassage(whole) {
  const entry = S.byHash.get(S.current);
  if (!entry || !S.scan) return;
  const body = { scan_id: S.scan.scan_id, passage_id: entry.passage.id, leaves_pc: !!S.passageRw.get(entry.passage.id)?.pr.sends_text };
  try {
    if (whole) await api("/rewrite-passage", body);
    else await api("/prioritise-passage", { ...body, dismissed: dismissedIn(entry.passage) });
  } catch (e) { return askRefused(e); }
  startPolling();
  await refreshPassage();
  $("h-passage").focus({ preventScroll: true });
  await refreshSuggestion(S.current, true);
}

/** Jump the queue: this paragraph, this passage's paragraphs, or its whole-passage rewrite goes next. */
async function moveUp(what) {
  const entry = S.byHash.get(S.current);
  if (!entry || !S.scan) return;
  const body = what === "paragraph" ? { scan_id: S.scan.scan_id, hash: S.current }
    : { scan_id: S.scan.scan_id, passage_id: entry.passage.id, whole: what === "whole", dismissed: dismissedIn(entry.passage) };
  try { await api("/next-in-line", body); }
  catch (e) { return viewMessage("passage", plainError(e), "error"); }
  await refreshSuggestion(S.current, true);
  await refreshPassage();
  $("h-passage").focus({ preventScroll: true });
}

function rewritesHtml(entry, s) {
  const { passage, para } = entry;
  const elsewhere = `<div class="actions">${hasPassageSection(passage) ? `<button class="primary" data-how="passage">Try the whole passage</button>` : ""}<button data-how="self">Edit it myself</button></div>`;
  const n = passage.paragraphs.findIndex((x) => x.hash === para.hash) + 1;
  if (passage.group === "cleared") return `<p>This passage is now clear. Lower on this detector only.</p>`;
  if (passage.decision) return `<p class="muted">${esc(decisionText(passage.decision))} You can change your answer below.</p>`;
  if (para.replaced) return `<p class="muted">You replaced this paragraph with a suggested rewrite.</p>`;
  if (S.dismissed.has(para.hash)) return `<p class="muted">You dismissed this paragraph for now.</p>`;
  if (!s || s.state === "unknown") return `<p class="muted">Loading rewrites…</p>`;
  if (s.state === "on_request") {
    if (hasPassageSection(passage)) return `<p class="muted">Not written yet: ask for the rewrites on the Whole passage tab.</p>${elsewhere}`;
    const b = suggestButton(s);
    return `<button id="suggest" class="primary">${esc(b.label)}</button><p class="muted">${esc(b.note)}</p>`;
  }
  if (s.state === "pending" || s.state === "running") {
    return `<div class="waiting" id="p-wait"><b id="wait-head"></b> <span id="wait-detail"></span>
      <div id="wait-bar" class="bar" hidden><div></div></div><button data-move="paragraph" hidden></button><p class="muted wait-hint" id="wait-hint"></p></div>`;
  }
  if (s.state === "unavailable") return `<p class="error">${esc(s.reason)}</p><button id="retry">Try again</button>`;
  if (!s.rewrites.length) return `<p class="muted">${esc(s.reason && s.reason.startsWith("Your other changes") ? s.reason : noRewriteText(passage, s.refused || [], hasPassageSection(passage)))}</p>${elsewhere}`;
  return s.rewrites.map((r, i) => `<details class="rewrite" data-i="${i}"${i === 0 ? " open" : ""}>
    <summary>Rewrite ${i + 1} · ${esc(rewriteLabel(r))}</summary>
    <div class="body"><div class="text" id="rw-text-${i}">${esc(r.text)}</div>
      <div class="actions"><button class="primary" data-replace="${i}"${S.edited ? " disabled" : ""}>Replace paragraph ${n} with this</button>
        <button class="link" data-compare="${i}" aria-pressed="false">Compare with original</button></div>
      <div class="caveat">Lower on this detector only.</div></div></details>`).join("");
}

const howTabs = (passage) => [["para", "This paragraph"], ...(hasPassageSection(passage) ? [["passage", "Whole passage"]] : []), ["self", "Myself"]];

function howNote(how, passage, s) {
  if (how === "para") return paragraphNote(s);
  if (how !== "passage") return "";
  const got = S.passageRw.get(passage.id);
  return passageNote(got && got.sig === passageSig(passage) ? got.pr : null);
}

/** Show one way of dealing with the passage; the others keep their rewrites and carry on behind their tabs. */
function showHow(how) {
  S.how = how;
  for (const panel of document.querySelectorAll("#p-card [data-panel]")) panel.hidden = panel.dataset.panel !== how;
  for (const b of document.querySelectorAll("#p-card .how button")) b.setAttribute("aria-pressed", String(b.dataset.how === how));
  if (!S.busy) clearMessage("passage");
  document.querySelector(`#p-card .how button[data-how="${how}"]`)?.focus({ preventScroll: true });
}

function renderPassage() {
  const entry = S.byHash.get(S.current);
  if (!entry) return;
  const { passage, para } = entry;
  if (!howTabs(passage).some(([how]) => how === S.how)) S.how = "para";
  const s = S.sugg.get(S.current);
  const m = meterModel(passage, S.thresholds);
  const n = passage.paragraphs.findIndex((x) => x.hash === para.hash) + 1;
  const reason = whyLine(passage.reasons);
  const pin = passage.group !== "cleared" && !para.replaced ? pinpointText(para, passage) : "";
  const phrases = phrasesIn(para);
  renderShowing();
  $("h-passage").textContent = m.label.split(":")[0];
  const open = [...document.querySelectorAll("#p-card details[open]")].map((d) => d.dataset.keep).filter(Boolean);
  $("p-card").innerHTML = `
    ${ratioLine(passage) ? `<p class="ratio">${esc(ratioLine(passage))}</p>` : ""}
    ${meterHtml(m)}
    <details data-keep="details"><summary>Details</summary><table class="details-table">${detailsRows(passage, S.thresholds)
      .map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join("")}</table></details>
    ${reason ? `<p class="why">Why: ${esc(reason)}</p>` : ""}
    <details class="info-tip" data-keep="about"><summary>(i) What this means</summary><p class="muted">${esc(ABOUT_PASSAGES)}</p>${pin ? `<p class="muted">${esc(pin)}</p>` : ""}</details>
    ${phrases ? `<p class="muted">Phrasing common in AI text here: ${phrases}</p>` : ""}
    <div class="how" role="group" aria-label="How to deal with it">${howTabs(passage).map(([how, label]) =>
      `<button data-how="${how}" aria-pressed="${how === S.how}">${label}<small id="note-${how}">${esc(howNote(how, passage, s))}</small></button>`).join("")}</div>
    <div data-panel="para"${S.how === "para" ? "" : " hidden"}>${rewritesHtml(entry, s)}</div>
    ${hasPassageSection(passage) ? `<div data-panel="passage"${S.how === "passage" ? "" : " hidden"}><div id="pr-card">${passageHtml(passage)}</div></div>` : ""}
    <div data-panel="self"${S.how === "self" ? "" : " hidden"}>
      <p class="muted">${passage.tip && !para.replaced ? esc(passage.tip) : "Rewrite it in Word in your own words, then Scan again."}</p>
      <div class="para-actions">${para.replaced || passage.decision ? "" : S.dismissed.has(para.hash)
        ? `<button id="undo-dismiss">Undo dismiss</button>` : `<button id="dismiss">Dismiss paragraph ${n} for now</button>`}</div></div>
    <div class="section-label">Your decision (whole passage)</div>
    <div class="decide">
      <button id="keep" title="Your own writing: recorded, and listed as kept in the disclosure report">Keep: my own writing</button>
      <button id="declare" title="Written with an AI tool: recorded, and listed as AI-assisted in the disclosure report">Declare AI-assisted</button></div>`;
  for (const k of open) { const d = document.querySelector(`#p-card details[data-keep="${k}"]`); if (d) d.open = true; }
  S.cardShown = cardKey(s);
  if ($("pr-card")) {
    S.passageShown = passageKey(passage);
    startPassageTicker();
    if (S.passageRw.get(passage.id)?.sig !== passageSig(passage)) refreshPassage();
  }
  clearInterval(S.waitTicker);
  if ($("p-wait")) { renderWait(); S.waitTicker = setInterval(renderWait, 1000); }  // the clock moves every second between polls
  scheduleDetailPoll(S.current);
}

/** The open paragraph's clock, bar and time left while its rewrites are written; text only, so focus stays put. */
function renderWait() {
  const s = S.sugg.get(S.current);
  if (!$("p-wait") || S.view !== "passage" || !s || !["pending", "running"].includes(s.state)) {
    clearInterval(S.waitTicker);
    return;
  }
  const w = waitingProgress(s, (Date.now() - (s.at || Date.now())) / 1000);
  $("wait-head").textContent = w.head;
  $("wait-detail").textContent = w.detail;
  $("wait-hint").textContent = w.hint;
  setBar("wait-bar", w.percent);
  showMove($("p-wait"), w.move);
}

function phrasesIn(para) {
  return S.phrases.filter((h) => h.word_index === para.word_index && h.hash === para.hash).map((h) => esc(phraseLine(h))).join("; ");
}

/** While the open paragraph's rewrites are being written, look again every 5 seconds. */
function scheduleDetailPoll(hash) {
  clearTimeout(S.detailTimer);
  const s = S.sugg.get(hash);
  if (s && (s.state === "pending" || s.state === "running")) S.detailTimer = setTimeout(() => S.current === hash && refreshSuggestion(hash, true), 5000);
}

async function refreshSuggestion(hash, rerender = false) {
  if (!S.scan) return;
  try {
    const s = await api(`/suggestions?scan_id=${encodeURIComponent(S.scan.scan_id)}&hash=${encodeURIComponent(hash)}`);
    S.sugg.set(hash, { ...s, at: Date.now() });  // when the service answered: the clock runs on from here
    S.sendsText = !!s.sends_text;
    S.states = patchState(S.states, hash, s);
  } catch (e) {
    if (e.status === 410) viewMessage(S.view === "phrase" ? "phrase" : "passage", COPY.expired, "error");
  }
  if (rerender && S.current === hash && S.view === "passage" && S.busy) { scheduleDetailPoll(hash); return; }  // not over a write in flight
  if (rerender && S.current === hash && S.view === "passage") {
    if (cardKey(S.sugg.get(hash)) !== S.cardShown) renderPassage();  // unchanged: leave focus and messages alone
    else scheduleDetailPoll(hash);
  }
}

// ------------------------------------------------------------------ replace, decide, dismiss

async function countBlockers(ctx, p) {
  const n = {};
  const tryCount = async (key, make) => {
    try { const c = make(); c.load("items"); await ctx.sync(); n[key] = c.items.length; } catch { n[key] = -1; }
  };
  await tryCount("footnotes", () => p.footnotes);
  await tryCount("endnotes", () => p.endnotes);
  await tryCount("comments", () => p.getRange().getComments());
  await tryCount("fields", () => p.fields);
  await tryCount("hyperlinks", () => p.getRange().getHyperlinkRanges());
  await tryCount("contentControls", () => p.contentControls);
  await tryCount("revisions", () => p.getTrackedChanges());
  return n;
}

/** The message under a replacement: which step it is on, with a clock, until stopped. */
function replacingSteps() {
  let label = "Replacing", since = Date.now();
  const show = () => viewMessage("passage", replaceStep(label, (Date.now() - since) / 1000), "waiting");
  show();
  const timer = setInterval(show, 1000);
  return { say: (next) => { label = next; since = Date.now(); show(); }, stop: () => clearInterval(timer) };
}

/** Grey out a view's buttons while one of them changes the document, and say what it is doing; returns the undo. */
function busy(view, btn, text) {
  const all = [...document.querySelectorAll(`#view-${view} button, #nav button`)].filter((b) => !b.disabled);
  const was = btn?.textContent;
  for (const b of all) b.disabled = true;
  if (btn) btn.textContent = text;
  S.busy = true;
  return () => { S.busy = false; for (const b of all) b.disabled = false; if (btn) btn.textContent = was; };
}

function nextStepButton(passage, hash) {
  const h = nextMarkedParagraph(passage, hash, S.dismissed);
  if (h) return `<div class="next-step"><button class="primary" data-go="${esc(h)}">Next marked paragraph &gt;</button></div>`;
  const next = stepIn(navPassages(), passage.id, 1);
  return next ? `<div class="next-step"><button class="primary" data-next-passage>Next marked paragraph &gt;</button></div>` : "";
}

async function replace(hash, index, btn) {
  const entry = S.byHash.get(hash);
  if (!entry || !S.scan) return;
  const done = busy("passage", btn, "Replacing…");
  if (await blockedUnsaved("passage", "Save the document first, so the review log knows which file the replacement belongs to.")) { done(); return; }
  const step = replacingSteps();
  let res = null;
  try {
    await Word.run(async (ctx) => {
      const p = await findParagraph(ctx, entry);
      if (!p) throw new Error("This paragraph changed since the scan; Rescan.");
      const current = wordText(p.text);
      const check = replaceAllowed({ ...(await countBlockers(ctx, p)), currentHash: await paraHash(current), scannedHash: hash });
      if (!check.ok) throw new Error(check.why);
      const { now } = await readPassage(ctx, entry.passage);
      const body = { scan_id: S.scan.scan_id, passage_id: entry.passage.id, hash, current_text: current, rewrite_index: index,
        passage_now: now };
      step.say("Checking the change");
      const checked = await api("/replace", { ...body, check: true });
      // Word drops its handle on a paragraph while the service works, so find it again just before writing
      const target = await findParagraph(ctx, entry);
      if (!target) throw new Error("This paragraph changed since the scan; Rescan.");
      S.selfSelect = Date.now();
      step.say("Putting the rewrite into Word");
      target.insertText(checked.text, "Replace");
      await ctx.sync();
      step.say("Scoring the passage again");
      try {
        res = await api("/replace", body);
      } catch (e) {  // not in the review log, so not in the document either
        try {
          const written = await findParagraph(ctx, { para: { hash: await paraHash(checked.text), word_index: entry.para.word_index } });
          written.insertText(current, "Replace");
          await ctx.sync();
        } catch {
          throw new Error(`Could not record the replacement, and the paragraph could not be put back: ${say("use Undo in Word")}. ${plainError(e)}`);
        }
        throw e;
      }
    });
  } catch (e) {
    step.stop();
    done();
    viewMessage("passage", plainError(e), "error", e.data?.rescan_passage ? `<div class="next-step">${RESCAN_BUTTON}</div>` : "");
    return;
  }
  step.stop();
  done();
  await removeMarks(entry.passage.paragraphs.map((x) => x.hash));
  entry.para.replaced = true;
  entry.passage.progress = res.progress;
  await goneWithRewrite(hash, entry.para.text, res.text);
  S.byHash.delete(hash);
  entry.para.hash = res.new_hash;
  entry.para.text = res.text;
  S.paragraphs[entry.para.word_index] = res.text;
  entry.passage.score = res.score;
  entry.passage.group = res.group || "cleared";
  S.byHash.set(res.new_hash, entry);
  for (const x of entry.passage.paragraphs) S.sugg.delete(x.hash);  // the others are graded again against the new text
  S.sugg.delete(hash);
  S.current = res.new_hash;
  if (res.group) await mark(entry.passage.paragraphs.map((x) => x.hash));
  renderAll();
  renderNav();
  renderPassage();
  viewMessage("passage", replacedText(res), "muted", nextStepButton(entry.passage, res.new_hash));
  settleFocus("passage");
  forgetOffer(entry.passage);
  refreshStates().catch(() => {});  // the other paragraphs' rewrites were graded again against the new text
}

/** The passage changed: the list's "ready" for it is out of date until the next answer. */
function forgetOffer(passage) {
  delete S.passageStates[passage.id];
  S.statesKey = "";
  refreshRun().catch(() => {});
}

/** Swap several paragraphs for a passage offer's rewrites: all of them, or none. */
async function replaceSet(source, btn) {
  const entry = S.byHash.get(S.current);
  const pr = entry && S.passageRw.get(entry.passage.id)?.pr;
  const offer = source === "whole" ? pr?.whole?.offer : pr?.combo;
  if (!offer || !S.scan) return;
  const { passage, para } = entry;
  const number = paragraphNumber(passage);
  const done = busy("passage", btn, "Replacing…");
  if (await blockedUnsaved("passage", "Save the document first, so the review log knows which file the replacement belongs to.")) { done(); return; }
  const step = replacingSteps();
  let res = null, at = null;
  try {
    await Word.run(async (ctx) => {
      const read = await readPassage(ctx, passage);
      at = read.at;
      for (const c of offer.paragraphs) {  // every one of them is checked before any is touched
        const p = read.items[at[c.pos]];
        const check = replaceAllowed({ ...(await countBlockers(ctx, p)), currentHash: await paraHash(wordText(p.text)), scannedHash: c.hash });
        if (!check.ok) throw new Error(`Nothing was replaced. Paragraph ${number(c.pos)}: ${check.why}`);
      }
      const body = { scan_id: S.scan.scan_id, passage_id: passage.id };
      step.say("Checking the passage");
      const checked = await api("/replace-set", { ...body, source, expect: offer.paragraphs.map((c) => c.hash),
        drafts: offer.paragraphs.map((c) => c.text), passage_now: read.now, dismissed: dismissedIn(passage) });
      const swapped = [];
      const putBack = async (head, why = "") => {
        try {
          const ps = ctx.document.body.paragraphs;
          ps.load("items/text");
          await ctx.sync();
          for (const [i, old] of swapped) ps.items[i].insertText(old, "Replace");
          await ctx.sync();
        } catch {
          return new Error(`${head}, and what was already changed could not be put back: ${say("use Undo in Word")}. ${why}`.trim());
        }
        const check = swapped.length ? "Check any bold or italics in the paragraphs it had already changed." : "";
        return new Error([`${head}; the passage is as it was.`, why, check].filter(Boolean).join(" "));
      };
      const live = await readPassage(ctx, passage);  // the handles read before the service worked are dropped by Word
      at = live.at;
      for (const c of offer.paragraphs) {
        if ((await paraHash(wordText(live.items[at[c.pos]].text))) !== c.hash) throw new Error(`Nothing was replaced. Paragraph ${number(c.pos)} changed; Rescan.`);
      }
      S.selfSelect = Date.now();
      step.say("Putting the rewrites into Word");
      for (const [i, c] of offer.paragraphs.entries()) {
        const p = live.items[at[c.pos]], old = p.text;
        try {
          p.insertText(checked.paragraphs[i].text, "Replace");
          await ctx.sync();
        } catch {
          throw await putBack(`Could not replace paragraph ${number(c.pos)}`);
        }
        swapped.push([at[c.pos], old]);
      }
      step.say("Scoring the passage again");
      try {
        res = await api("/replace-set-done", { ...body, token: checked.token });
      } catch (e) {  // not in the review log, so not in the document either
        throw await putBack("Could not record the replacement", plainError(e));
      }
    });
  } catch (e) {
    step.stop();
    done();
    viewMessage("passage", plainError(e), "error", e.data?.rescan_passage ? `<div class="next-step">${RESCAN_BUTTON}</div>` : "");
    return;
  }
  step.stop();
  done();
  await removeMarks(passage.paragraphs.map((x) => x.hash));
  for (const x of passage.paragraphs) { S.byHash.delete(x.hash); S.sugg.delete(x.hash); x.word_index = at[x.pos]; }
  for (const [i, c] of offer.paragraphs.entries()) await goneWithRewrite(c.hash, passage.paragraphs.find((q) => q.pos === c.pos).text, res.paragraphs[i].text);
  offer.paragraphs.forEach((c, i) => {
    const x = passage.paragraphs.find((q) => q.pos === c.pos);
    Object.assign(x, { hash: res.paragraphs[i].new_hash, text: res.paragraphs[i].text, replaced: true });
    S.paragraphs[x.word_index] = x.text;
  });
  for (const x of passage.paragraphs) S.byHash.set(x.hash, { passage, para: x });
  passage.score = res.score;
  passage.group = res.group || "cleared";
  passage.progress = res.progress;
  S.passageRw.delete(passage.id);
  S.compareOpen.clear();
  const here = (passage.paragraphs.find((x) => x.pos === para.pos) || passage.paragraphs[0]).hash;
  S.current = here;
  forgetOffer(passage);
  if (res.group) await mark(passage.paragraphs.map((x) => x.hash));
  renderAll();
  renderNav();
  renderPassage();
  viewMessage("passage", replacedText(res), "muted", nextStepButton(passage, here));
  settleFocus("passage");
  refreshStates().catch(() => {});
  await refreshSuggestion(here, true);
}

/** The open passage only, read from Word as it is now and scored again: seconds, not a whole scan. */
async function rescanPassage(btn) {
  const entry = S.byHash.get(S.current);
  if (!entry || !S.scan) return;
  const { passage, para } = entry;
  const pos = para.pos;
  const done = busy("passage", btn, "Scanning…");
  viewMessage("passage", "Scanning this passage again…", "waiting");
  try {
    const { now } = await Word.run((ctx) => readPassage(ctx, passage));
    const res = await api("/rescan-passage", { scan_id: S.scan.scan_id, passage_id: passage.id, passage_now: now });
    const old = passage.paragraphs.map((x) => x.hash);
    await removeMarks(old);
    await removePhraseMarks();
    const { paragraphs, ...figures } = res.passage;
    Object.assign(passage, figures);
    const byOld = new Map(paragraphs.map((x) => [x.old_hash, x]));
    for (const h of old) { S.byHash.delete(h); S.sugg.delete(h); }
    for (const x of passage.paragraphs) {
      const { old_hash: was, ...next } = byOld.get(x.hash);
      Object.assign(x, next);
      if (S.dismissed.delete(was) && x.hash === was) S.dismissed.add(was);  // an edited paragraph is no longer dismissed
      S.byHash.set(x.hash, { passage, para: x });
    }
    for (const x of passage.paragraphs) S.paragraphs[x.word_index] = x.text;
    const at = new Map(passage.paragraphs.map((x) => [x.pos, x.word_index]));
    replaceHints(S, new Set(at.values()), res.phrases.map((h) => ({ ...h, word_index: at.get(h.pos) })));
    S.current = (passage.paragraphs.find((x) => x.pos === pos) || passage.paragraphs[0]).hash;
    S.edited = S.stale = false;
    S.passageRw.delete(passage.id);
    forgetOffer(passage);
    await mark(passage.paragraphs.map((x) => x.hash));
    await markPhrases();
    done();
    renderAll();
    renderNav();
    renderPassage();
    viewMessage("passage", rescanText(meterModel(passage, S.thresholds).label.split(":")[0]));
    settleFocus("passage");
    startPolling();
    await refreshSuggestion(S.current, true);
  } catch (e) {
    done();
    viewMessage("passage", plainError(e), "error");
  }
}

async function decide(hash, decision, btn) {
  const entry = S.byHash.get(hash);
  if (!entry || !S.scan) return;
  if (await blockedUnsaved("passage", "Save the document first, so the review log knows which file the answer belongs to.")) return;
  const done = busy("passage", btn, "Recording…");
  try {
    const res = await api("/decide", { scan_id: S.scan.scan_id, passage_id: entry.passage.id, decision });
    done();
    entry.passage.decision = res.status;
    forgetOffer(entry.passage);
    await removeMarks(entry.passage.paragraphs.map((x) => x.hash));
    renderAll();
    renderPassage();
    const next = stepIn(navPassages(), entry.passage.id, 1);
    viewMessage("passage", decisionText(res.status), "muted", next ? `<div class="next-step"><button class="primary" data-next-passage>Next passage &gt;</button></div>` : "");
    settleFocus("passage");
  } catch (e) {
    done();
    viewMessage("passage", plainError(e), "error");
  }
}

async function dismiss(hash) {
  S.dismissed.add(hash);
  await removeMarks([hash]);
  renderPassage();
  renderAll();
  viewMessage("passage", "Dismissed for now: its underline is hidden. Nothing is recorded.", "muted",
    ` <button class="link" id="undo-dismiss-msg">Undo</button>${nextStepButton(S.byHash.get(hash).passage, hash)}`);
  settleFocus("passage");
  S.statesKey = "";
  refreshStates().catch(() => {});  // an offer for the passage leaves a dismissed paragraph alone
}

async function undoDismiss(hash) {
  S.dismissed.delete(hash);
  await mark([hash]);
  renderPassage();
  renderAll();
  viewMessage("passage", "Underline back.");
  settleFocus("passage");
  S.statesKey = "";
  refreshStates().catch(() => {});
}

/** Answers that say where rewrites are written go out of date when the rewriter changes: ask again. */
function forgetRewriterAnswers() {
  S.sugg.clear();
  S.passageRw.clear();
  S.statesKey = "";
}

/** A request for rewrites was refused. If the rewriter changed since the button was drawn, draw it again. */
async function askRefused(e) {
  if (e.data?.rewriter_changed) {
    forgetRewriterAnswers();
    S.sendsText = true;
    try { S.settings = await api("/settings"); renderChip(); } catch { /* the buttons say it regardless */ }
    renderPassage();
    await refreshSuggestion(S.current, true);
  }
  viewMessage("passage", plainError(e), "error");
}

async function askForRewrites() {
  try { await api("/prioritise", { scan_id: S.scan.scan_id, hash: S.current, leaves_pc: !!S.sugg.get(S.current)?.sends_text }); }
  catch (e) { return askRefused(e); }
  startPolling();  // the paragraph joins the queue: keep the timer and the list status moving
  await refreshSuggestion(S.current, true);
}

// ------------------------------------------------------------------ phrase hints: underlines and Word ranges

async function removePhraseMarks() {
  if (!S.annotations || !S.phraseAnn.size) return;
  const ids = [...S.phraseAnn.keys()];
  await Word.run(async (ctx) => {
    for (const id of ids) ctx.document.getAnnotationById(id).delete();
    await ctx.sync().catch(() => {});
  });
  S.phraseAnn.clear();
}

async function phraseRange(ctx, hit) {
  // The paragraph nearest where the scan found it, then the same occurrence of the phrase inside it.
  const ps = ctx.document.body.paragraphs;
  ps.load("items/text");
  await ctx.sync();
  const hashes = await Promise.all(ps.items.map((p) => paraHash(p.text)));
  const i = nearestIndex(hashes, hit.hash, hit.word_index);
  if (i < 0) return null;
  return { p: ps.items[i], text: ps.items[i].text };
}

async function markPhrases() {
  if (!S.annotations || !S.phrases.length || !HINT_TYPES.includes(S.type)) return;  // only the kind on show
  await Word.run(async (ctx) => {
    const ps = ctx.document.body.paragraphs;
    ps.load("items/text");
    await ctx.sync();
    const hashes = await Promise.all(ps.items.map((p) => paraHash(p.text)));
    const byPara = new Map();
    S.phrases.forEach((hit, k) => {
      if (S.phraseDismissed.has(k) || hintKind(hit) !== S.type) return;
      const i = nearestIndex(hashes, hit.hash, hit.word_index);
      if (i < 0) return;  // edited since the scan: no mark rather than a wrong one
      if (!byPara.has(i)) byPara.set(i, []);
      byPara.get(i).push(k);
    });
    const pending = [];
    for (const [i, ks] of byPara) {
      const critiques = ks.map((k) => ({
        colorScheme: "Blue", start: S.phrases[k].start, length: S.phrases[k].length,
        // no options on Word's card: a swap made there would never reach the pane, which would then show the wrong text
        popupOptions: { brandingTextResourceId: "Card.Brand", subtitleResourceId: "Card.PhraseSubtitle", titleResourceId: "Card.Phrase", suggestions: [] },
      }));
      pending.push([ks, ps.items[i].insertAnnotations({ critiques })]);
    }
    await ctx.sync();
    for (const [ks, result] of pending) (result.value || []).forEach((id, j) => S.phraseAnn.set(id, ks[j]));
  }).catch((e) => viewMessage("list", `Phrase hints could not be underlined: ${e.message}`, "warning"));
}

// The Word range of text[start:end] in paragraph p: the same occurrence as in the text. Word searches at most 255
// characters, so a longer stretch is found by its head and its tail.
async function rangeIn(ctx, p, text, start, end) {
  const find = async (sub, at) => {
    const rs = p.search(sub, { matchCase: false });
    rs.load("items");
    await ctx.sync();
    const n = text.slice(0, at).toLowerCase().split(sub.toLowerCase()).length - 1;
    return rs.items[n] || (rs.items.length === 1 ? rs.items[0] : null);
  };
  const needle = text.slice(start, end);
  if (!needle.trim()) return null;
  if (needle.length <= 255) return find(needle, start);
  const head = await find(needle.slice(0, 255), start), tail = await find(needle.slice(-255), end - 255);
  return head && tail ? head.expandTo(tail) : null;
}

// The marked words themselves in Word: the underline's own range when it is there, else the same occurrence of the
// words in the paragraph nearest where the scan found them.
async function phraseOccurrence(ctx, hit, k) {
  const found = await phraseRange(ctx, hit);
  if (!found) return null;
  const needle = found.text.slice(hit.start, hit.start + hit.length);
  const id = [...S.phraseAnn].find(([, v]) => v === k)?.[0];
  if (id) {
    try {
      const r = ctx.document.getAnnotationById(id).critiqueAnnotation.range;
      r.load("text");
      await ctx.sync();
      if (r.text.toLowerCase() === needle.toLowerCase()) return { range: r, text: found.text, needle };
    } catch { /* an older Word, or the underline is gone: search instead */ }
  }
  const range = await rangeIn(ctx, found.p, found.text, hit.start, hit.start + hit.length);
  return range ? { range, text: found.text, needle } : null;
}

const selectPhrase = (k) => selectInWord(async (ctx) => (await phraseOccurrence(ctx, S.phrases[k], k))?.range);

async function selectSentence(k) {
  const hit = S.phrases[k];
  await selectInWord(async (ctx) => {
    const found = await phraseRange(ctx, hit);
    if (!found) return null;
    const [s, e] = sentenceSpan(found.text, hit.start, hit.start + hit.length);
    return rangeIn(ctx, found.p, found.text, s, e);
  });
}

async function dropPhraseMarks(ks) {
  const ids = [...S.phraseAnn].filter(([, v]) => ks.includes(v)).map(([id]) => id);
  await Word.run(async (ctx) => { for (const id of ids) ctx.document.getAnnotationById(id).delete(); await ctx.sync(); }).catch(() => {});
  for (const id of ids) S.phraseAnn.delete(id);
  for (const k of ks) S.phraseDismissed.add(k);
}

// Swap a listed option in for the marked words in Word, and move the other marks in that paragraph with the text.
// Not logged: a dictionary swap is not AI-written text.
async function swapAlternative(k, i, select = true) {
  const hit = S.phrases[k], alt = hit?.alternatives?.[i];
  if (!alt) throw new Error("No such option.");
  S.selfSelect = Date.now();
  await Word.run(async (ctx) => {
    const found = await phraseOccurrence(ctx, hit, k);
    if (!found) throw new Error(say("Could not find these words in the document: they changed since the scan. Rescan."));
    await dropPhraseMarks([k]);  // the underline off first, so Word does not keep a card for words that are gone
    const put = found.range.insertText(alt.text, "Replace");
    if (select) put.select();  // show the change in the document
    await ctx.sync();
    const now = found.text.slice(0, hit.start) + alt.text + found.text.slice(hit.start + hit.length);
    const delta = alt.text.length - hit.length, newHash = await paraHash(now);
    for (const other of S.phrases) {  // the other marks in this paragraph move with the text
      if (other === hit || other.word_index !== hit.word_index || other.hash !== hit.hash) continue;
      if (other.start >= hit.start + hit.length) other.start += delta;
      other.hash = newHash;
    }
    const oldHash = hit.hash;
    S.paragraphs[hit.word_index] = now;
    hit.hash = newHash;
    moveHash(S, oldHash, newHash, now);  // the passage follows its new text, so Replace still accepts it
    // the service follows too; if it cannot, Replace says the paragraph changed and a Rescan puts it right
    await api("/phrase-swap", { scan_id: S.scan.scan_id, word_index: hit.word_index, hash: oldHash, start: hit.start,
      length: hit.length, phrase: hit.phrase, text: alt.text }).catch(() => {});
  });
  S.phraseDone.add(k);
  return alt;
}

// ------------------------------------------------------------------ phrase view

async function openHint(k, { select = false } = {}) {
  const hit = S.phrases[k];
  if (!hit) return;
  S.hint = k;
  S.current = null;
  S.stale = false;
  S.lastOpened = `h${k}`;
  clearMessage("phrase");
  showView("phrase", { focus: false });
  renderNav();
  renderHint();
  $("h-phrase").focus({ preventScroll: true });
  if (select) await selectPhrase(k);
  if (S.contextJobs.has(k)) pollVersions(k, S.contextJobs.get(k));
}

function renderHintShowing() {
  const k = S.hint, hit = S.phrases[k];
  const entry = [...S.byHash.values()].find((x) => x.para.word_index === hit.word_index);
  const where = `${entry?.passage.section ? esc(entry.passage.section) + " · " : ""}the sentence holding the marked words`;
  const box = $("h-showing");
  box.className = `showing${S.stale ? " stale" : ""}`;
  box.innerHTML = `<div class="label">${say("Showing in Word")}</div><div class="where">${where}</div>
    <blockquote>${phraseContext(hit)}</blockquote>
    ${S.stale ? `<p class="note">Your cursor has left these words.</p>` : ""}
    <div class="actions"><button class="link" data-goto-phrase="${k}">${say("Show it in Word")}</button></div>`;
}

function renderHint() {
  const k = S.hint, hit = S.phrases[k];
  if (!hit) return;
  renderHintShowing();
  const alts = hit.alternatives || [];
  const note = S.sendsText ? `<p class="muted">Sends this sentence and its paragraph to Anthropic; it leaves this PC.</p>` : "";
  $("h-card").innerHTML = `
    <p>${esc(phraseLine(hit))}</p>
    <details class="info-tip"><summary>(i) About phrase hints</summary><p class="muted">${esc(COPY.phraseHint)}</p></details>
    ${S.phraseDone.has(k) ? `<p class="muted">✓ Changed.</p>` : `
    <h3>Plainer options</h3>
    ${alts.length ? alts.map((a, i) => `<div class="option"><span class="text">${esc(a.text.trim() ? a.text : JSON.stringify(a.text))}</span>
      <button class="primary" data-alt="${i}">Use "${esc(a.text.trim() || a.text)}"</button><span class="label">${esc(alternativeLine(a))}</span></div>`).join("")
      : `<p class="muted">No listed option for this one: it needs the sentence rewritten.</p>`}
    <h3>Versions of this sentence</h3>
    <div id="context"><button id="phrase-context" title="The rewriter writes this sentence three ways, in your style; a version you use is recorded in the review log">Suggest versions of this sentence</button>${note}</div>
    <div class="para-actions"><button id="phrase-dismiss">Remove this mark</button></div>`}`;
}

const nextHintButton = (k) => (stepHint(S.phrases, k, 1, hintGone()) != null
  ? `<div class="next-step"><button class="primary" data-next-hint>Next hint &gt;</button></div>` : "");

async function useAlternative(k, i, btn) {
  const done = busy("phrase", btn, "Changing…");
  try {
    const alt = await swapAlternative(k, i);
    done();
    renderHint();
    renderNav();
    renderAll();
    viewMessage("phrase", `✓ Changed to "${alt.text.trim() || alt.text}" ${say("(selected in the document)")}.`, "muted", nextHintButton(k));
    settleFocus("phrase");
    refreshStates().catch(() => {});  // the paragraph's passage changed: its rewrites are graded again
  } catch (e) {
    done();
    viewMessage("phrase", plainError(e), "error");
  }
}

async function removeHint(k) {
  await dropPhraseMarks([k]);
  renderAll();
  renderNav();
  $("h-card").innerHTML = `<p class="muted">Mark removed.</p>`;
  viewMessage("phrase", "", "muted", nextHintButton(k));
  settleFocus("phrase");
}

async function suggestInContext(k) {
  const hit = S.phrases[k];
  if (!hit || !$("context") || !S.scan) return;
  selectSentence(k);  // the sentence being rewritten, selected in the document
  $("context").innerHTML = `<p class="waiting">Starting…</p>`;
  try {
    const { job } = await api("/phrase-suggest", { scan_id: S.scan.scan_id, word_index: hit.word_index, hash: hit.hash,
      start: hit.start, length: hit.length, phrase: hit.phrase, leaves_pc: S.sendsText });
    S.contextJobs.set(k, job);
    pollVersions(k, job);
  } catch (e) {
    if (e.data?.rewriter_changed) {  // redraw the button with its note, then say why nothing was sent
      forgetRewriterAnswers();
      S.sendsText = true;
      renderHint();
      return viewMessage("phrase", plainError(e), "error");
    }
    $("context").innerHTML = `<p class="error">${esc(plainError(e))}</p>`;
  }
}

/** Show a versions job for hint k while that hint is open; it keeps going on the service if the author moves on. */
function pollVersions(k, job) {
  const here = () => S.view === "phrase" && S.hint === k && $("context");
  const tick = async () => {
    if (!here()) return;
    let r;
    try { r = await api(`/phrase-suggest?job=${encodeURIComponent(job)}`); } catch (e) { if (here()) $("context").innerHTML = `<p class="error">${esc(plainError(e))}</p>`; return; }
    if (!here()) return;
    if (r.state === "running") {
      $("context").innerHTML = `<p class="waiting">${esc(contextWaitText(r))}. If paragraph rewrites are being written, this waits for the current one.</p>`;
      setTimeout(tick, 1000);
      return;
    }
    if (r.state !== "ready" || !r.versions.length) { $("context").innerHTML = `<p class="muted">${esc(r.reason || "No version came back.")}</p>`; return; }
    $("context").innerHTML = r.versions.map((v, i) => `<details class="rewrite"${i === 0 ? " open" : ""}>
      <summary>Version ${i + 1} · ${esc(contextLabel(v))}</summary>
      <div class="body"><div class="text">${esc(v.text)}</div>
        <div class="actions"><button class="primary" data-ctx="${i}" data-job="${esc(job)}">Use this version</button>
          <button class="link" data-goto-sentence="${k}">${say("Show the sentence in Word")}</button></div>
        <div class="caveat">Written by ${esc(r.rewriter)}; recorded in the review log if used.</div></div></details>`).join("");
  };
  tick();
}

async function useInContext(k, job, i, btn) {
  const hit = S.phrases[k];
  if (!hit || !S.scan) return;
  if (await blockedUnsaved("phrase", "Save the document first, so the review log knows which file the change belongs to.")) return;
  const done = busy("phrase", btn, "Changing…");
  try {
    let res;
    await Word.run(async (ctx) => {
      const found = await phraseRange(ctx, hit);
      if (!found) throw new Error("This paragraph changed since the scan; Rescan.");
      const current = wordText(found.p.text);
      const check = replaceAllowed({ ...(await countBlockers(ctx, found.p)), currentHash: await paraHash(current), scannedHash: hit.hash });
      if (!check.ok) throw new Error(check.why);
      res = await api("/phrase-replace", { scan_id: S.scan.scan_id, job, index: i, current_text: current });
      S.selfSelect = Date.now();
      found.p.insertText(res.paragraph, "Replace");
      await ctx.sync();
    });
    done();
    // every mark in this paragraph has moved: drop them rather than leave them in the wrong place
    const gone = S.phrases.map((h, j) => [h, j]).filter(([h]) => h.word_index === hit.word_index && h.hash === hit.hash).map(([, j]) => j);
    await dropPhraseMarks(gone);
    S.phraseDone.add(k);
    S.paragraphs[hit.word_index] = res.paragraph;
    let message = "Changed. Recorded in the review log.";
    const entry = [...S.byHash.values()].find((x) => x.para.word_index === hit.word_index);
    if (entry && res.passage_id) {
      await removeMarks(entry.passage.paragraphs.map((x) => x.hash));
      S.byHash.delete(entry.para.hash);
      entry.para.hash = res.new_hash;
      entry.para.text = res.paragraph;
      entry.passage.score = res.score;
      entry.passage.group = res.group || "cleared";
      entry.passage.progress = res.progress;
      S.byHash.set(res.new_hash, entry);
      if (res.group) await mark(entry.passage.paragraphs.map((x) => x.hash));
      message = replacedText(res).replace("Replaced.", "Changed.");
    }
    renderAll();
    renderNav();
    renderHint();
    viewMessage("phrase", message, "muted", nextHintButton(k));
    settleFocus("phrase");
    refreshStates().catch(() => {});
  } catch (e) {
    done();
    viewMessage("phrase", plainError(e), "error");
  }
}

/** Hints in a paragraph a rewrite just replaced, whose words are not in the rewrite, went with it. */
async function goneWithRewrite(oldHash, oldText, newText) {
  const ks = clearedHits(S.phrases, oldHash, oldText, newText, S.phraseDone);
  if (!ks.length) return;
  await dropPhraseMarks(ks);
  for (const k of ks) S.phraseGone.add(k);
}

// ------------------------------------------------------------------ change all (the em dash preview, for any hint kind)

const KIND_NAMES = { symbols: "symbols and formatting marks", words: "words", phrases: "phrases", patterns: "patterns" };

function bulkKeys(kind) {
  return S.phrases.map((_, k) => k).filter((k) => hintKind(S.phrases[k]) === kind && !S.phraseDismissed.has(k) && !S.phraseDone.has(k)
    && !S.phraseGone.has(k) && S.phrases[k].alternatives?.length);
}

const allDashes = (ks) => ks.length > 0 && ks.every((k) => S.phrases[k].phrase === "em_dash");
const bulkLabel = (kind, n) => (allDashes(bulkKeys(kind)) ? `Fix all ${n} em dash${n === 1 ? "" : "es"}…` : `Change all ${n} ${KIND_NAMES[kind]}…`);

function dashPreview(k) {
  const hit = S.phrases[k], alt = hit.alternatives[0];
  const text = S.paragraphs[hit.word_index] || "";
  const a = Math.max(0, hit.start - 30), b = Math.min(text.length, hit.start + hit.length + 30);
  return `${a > 0 ? "…" : ""}${esc(text.slice(a, hit.start))}<del>${esc(text.slice(hit.start, hit.start + hit.length))}</del><ins>${esc(alt.text)}</ins>`
    + `${esc(text.slice(hit.start + hit.length, b))}${b < text.length ? "…" : ""}`;
}

function openBulk(kind) {
  S.bulk = kind;
  const ks = bulkKeys(kind);
  clearMessage("dashes");
  showView("dashes");
  $("h-dashes").textContent = allDashes(ks) ? "Fix em dashes" : `Change ${KIND_NAMES[kind]}`;
  $("d-card").innerHTML = `<p>${esc(allDashes(ks) ? COPY.dashSummary(ks.length) : COPY.bulkSummary(ks.length))}</p>
    <details><summary>Show the ${ks.length} change${ks.length === 1 ? "" : "s"}</summary>
      ${ks.map((k) => `<p><button class="link" data-goto-phrase="${k}" title="${say("Show it in Word")}">${dashPreview(k)}</button></p>`).join("")}</details>
    <div class="actions"><button class="primary" id="dashes-go">Change all ${ks.length}</button><button data-back>Cancel</button></div>`;
}

async function fixAllDashes(btn) {
  const ks = bulkKeys(S.bulk);
  const done = busy("dashes", btn, `Changing ${ks.length}…`);
  let changed = 0;
  const missed = [];
  for (const k of ks) {
    try { await swapAlternative(k, 0, false); changed++; } catch { missed.push(k); }
  }
  done();
  btn.disabled = true;
  renderAll();
  viewMessage("dashes", say(COPY.dashDone(changed, missed.length)), missed.length ? "warning" : "muted");
}

// ------------------------------------------------------------------ background refresh

/** Every paragraph's rewrite state in one request; redraws the list (and the nav) only when something changed. */
async function refreshStates() {
  if (!S.scan) return;
  const set = [...S.dismissed];
  const st = await api(`/suggestion-states?scan_id=${encodeURIComponent(S.scan.scan_id)}${set.length ? `&dismissed=${set.join(",")}` : ""}`);
  const switched = S.sendsText !== !!st.sends_text;
  S.sendsText = !!st.sends_text;
  S.combining = !!st.combining;
  const key = JSON.stringify([st.states, st.passages, st.sends_text]);
  if (key === S.statesKey || S.busy) return;  // while a write is in flight the next poll applies it
  const was = JSON.stringify(S.states[S.current]);
  S.statesKey = key;
  S.states = st.states;
  S.passageStates = st.passages || {};
  renderAll();
  if (S.view === "passage") {
    renderNav();
    if (S.current && (switched || was !== JSON.stringify(S.states[S.current]))) refreshSuggestion(S.current, true);
    refreshPassage();  // a paragraph written, or an offer worked out: the passage's section may have more to show
  }
}

// ------------------------------------------------------------------ Create rewrites for all

async function refreshRun() {
  if (!S.scan) return;
  const a = await api(`/all-status?scan_id=${encodeURIComponent(S.scan.scan_id)}`);
  S.all = { ...a, at: Date.now() };
  renderRewriteTimer();  // which draws the run too
}

/** The list header's run: its line, bar and Stop while it goes; otherwise the button to start or resume one. Returns
 * whether it announced something new. */
function renderRun() {
  const a = S.all;
  $("all-run").hidden = !a;
  if (!a) return;
  const dt = a.run.state === "running" ? (Date.now() - a.at) / 1000 : 0;
  const run = { ...a.run, elapsed: (a.run.elapsed || 0) + dt, left: a.run.left == null ? null : Math.max(0, a.run.left - dt) };
  const mine = !run.doc || run.doc === (S.scanPath || Office.context.document.url || "");  // a stopped run of another file is not resumed here
  const line = run.state === "running" || mine ? runLine(run) : null;
  const el = $("all-line");
  el.hidden = !line;
  if (line) el.innerHTML = `<b>${esc(line.head)}</b> <span class="muted">${esc(line.detail)}</span>`;
  const spoke = !!line && line.head !== S.runHead;
  if (spoke) announce(line.head);
  S.runHead = line?.head || "";
  setBar("all-bar", line?.action === "stop" && run.total ? (100 * run.done) / run.total : null);
  $("all-stop").hidden = line?.action !== "stop";
  const offer = a.offered && line?.action !== "stop" && !S.sendsText;
  const button = $("create-all");
  button.hidden = !offer || S.confirmAll;
  if (offer) {
    button.dataset.resume = line ? "1" : "";
    button.textContent = (line ? resumeLabel : createAllLabel)(a.to_write, a.seconds_per_paragraph);
  }
  $("all-confirm").hidden = !offer || !S.confirmAll;
  return spoke;
}

function askCreateAll() {
  if ($("create-all").dataset.resume) return startAll();  // already agreed to when the run was started
  S.confirmAll = true;
  renderRun();
  $("all-start").focus();
}

async function startAll() {
  S.confirmAll = false;
  try { await api("/create-all", { scan_id: S.scan.scan_id }); await refreshRun(); }
  catch (e) { setSummary(plainError(e), "error"); renderRun(); return; }
  startPolling();
  ($("all-stop").hidden ? $("h-list") : $("all-stop")).focus();
}

async function stopAll() {
  try { await api("/stop-all", {}); await refreshRun(); } catch (e) { return setSummary(plainError(e), "error"); }
  ($("create-all").hidden ? $("h-list") : $("create-all")).focus();
}

function startPolling() {
  clearInterval(S.polling);
  clearInterval(S.ticker);
  const poll = async () => {
    if (!S.scan) return;
    try {
      const p = await api("/progress");
      S.rw = { p, at: Date.now() };
      await refreshRun();
      await refreshStates();
      const working = S.combining || S.all?.run.state === "running" || Object.values(S.states).some((s) => waitingStates.includes(s.state));
      if (!working && (!p.total || p.ready >= p.total)) { clearInterval(S.polling); clearInterval(S.ticker); }
    } catch (e) {
      if (e.status === 410) { clearInterval(S.polling); clearInterval(S.ticker); setSummary(COPY.expired, "error"); }
    }
  };
  S.polling = setInterval(poll, 5000);
  S.ticker = setInterval(renderRewriteTimer, 1000);  // the clock moves every second between polls
  poll();
}

// ------------------------------------------------------------------ settings view

function renderSettingsForm() {
  const s = S.settings || {};
  $("s-card").innerHTML = `
    <fieldset><legend>Where rewrites are written</legend>
      <div class="card"><label class="check"><input type="radio" name="where" value="local"${s.claude_opt_in ? "" : " checked"}>
        <span class="title">${esc(REWRITER_CARDS.local.title)}</span></label><span class="note">${esc(REWRITER_CARDS.local.note)}</span>
        <label class="model-label" for="local-model">Model</label><select id="local-model"></select>
        <div id="models-msg" class="muted"></div></div>
      <div class="card"><label class="check"><input type="radio" name="where" value="claude"${s.claude_opt_in ? " checked" : ""}>
        <span class="title">${esc(REWRITER_CARDS.claude.title)}</span></label><span class="note">${esc(REWRITER_CARDS.claude.note)}</span>
        <label class="model-label" for="claude-model">Model</label><select id="claude-model"></select>
        <div id="claude-confirm" class="confirm" hidden>
          <p class="warning" id="claude-notice"></p>
          <label class="check"><input id="claude-excerpts" type="checkbox"> Also send my style excerpts (closer to my voice)</label>
          <div id="key-entry"><label>Anthropic API key <input id="api-key" type="password" autocomplete="off" spellcheck="false"></label>
            <div class="muted" id="key-note"></div></div>
          <div id="key-saved" class="muted" hidden>Using your saved key ending <b id="key-hint"></b>. <button class="link" id="key-change">Change key</button></div>
          <div class="actions"><button id="claude-yes" class="primary">I understand, use Claude</button><button id="claude-no">Cancel</button></div>
        </div></div>
    </fieldset>
    <fieldset class="radios"><legend>How strict the scan is</legend>
      <p class="muted">How many of your own passages may be flagged by mistake:</p>
      ${[["strict", "About 1 in 100"], ["balanced", "About 3 in 100"], ["sensitive", "About 5 in 100"]].map(([v, t]) =>
        `<label><input type="radio" name="sensitivity" value="${v}"${S.sensitivity === v ? " checked" : ""}> ${t}</label>`).join("")}
      <p class="muted">Takes effect on the next scan.</p></fieldset>
    <label class="check"><input id="include-undated" type="checkbox"${s.include_undated ? " checked" : ""}> Also use my undated long documents as style examples</label>
    <p><button id="clear-marks-settings">${say("Remove all underlines from the document")}</button></p>
    <p class="muted" id="usage"></p>`;
}

async function openSettings() {
  if (S.view === "settings") return;
  clearMessage("settings");
  showView("settings");
  try {
    S.settings = await api("/settings");
    renderChip();
  } catch (e) { viewMessage("settings", plainError(e), "error"); }
  renderSettingsForm();
  $("claude-notice").textContent = S.settings?.claude_notice || "";
  settingsNote(S.settings);
  await loadModels();
}

function settingsNote(s) {
  if (!s) return;
  const bits = [];
  if (s.key_rejected) bits.push("Anthropic refused your API key: choose Claude again to enter it.");
  if (!s.excerpts_ready) bits.push("Your style examples are still loading.");
  if (usageLine(s.claude_usage)) bits.push(usageLine(s.claude_usage));
  $("usage").textContent = bits.join(" ");
}

async function loadModels() {
  const local = $("local-model"), claude = $("claude-model");
  const s = S.settings || {};
  try {
    const m = await api("/models");
    S.models = m.models;
    const opts = (kind, current) => {
      const list = m.models.filter((x) => x.kind === kind);
      const missing = kind === "local" && current && !list.some((x) => x.name === current)
        ? `<option value="${esc(current)}">${esc(current)}${m.error ? "" : ` (${COPY.notInstalled})`}</option>` : "";
      return missing + list.map((x) => `<option value="${esc(x.name)}">${esc(x.label.replace(" · sends text to Anthropic", ""))}</option>`).join("");
    };
    local.innerHTML = opts("local", s.local_rewriter);
    claude.innerHTML = opts("claude", s.claude_model);
    local.value = s.local_rewriter || "";
    claude.value = s.claude_model || "";
    $("models-msg").innerHTML = m.error ? `${esc(COPY.modelsDown)} <button class="link" id="models-again">Check again</button>` : "";
  } catch (e) { $("models-msg").textContent = plainError(e); }
}

async function saveSettings(body) {
  try {
    const s = await api("/settings", body);
    S.settings = s;
    renderChip();
    $("claude-confirm").hidden = true;
    $("api-key").value = "";
    S.sendsText = !!s.claude_opt_in;  // the phrase view's "leaves this PC" note and the list badges follow at once
    forgetRewriterAnswers();          // and no passage button keeps saying "on this PC"
    if (S.scan) startPolling();       // local rewriting may start now; Claude waits to be asked
    viewMessage("settings", `Saved. Rewrites are written ${s.claude_opt_in ? `by Claude (${s.claude_model}); text leaves this PC` : `on this PC (${s.local_rewriter})`}.`);
    settingsNote(s);
    return true;
  } catch (e) {
    viewMessage("settings", plainError(e), "error");
    return false;
  }
}

function showClaudeConfirm() {
  const s = S.settings || {};
  const needKey = !s.has_api_key || s.key_rejected;
  $("key-entry").hidden = !needKey;
  $("key-saved").hidden = needKey;
  $("key-hint").textContent = s.key_hint || "";
  $("key-note").textContent = s.key_kept === false ? "Kept until the service stops."
    : "Kept encrypted for your Windows account on this PC; asked for again only if it changes or Anthropic refuses it.";
  $("claude-excerpts").checked = !!s.send_excerpts_to_claude;
  $("api-key").value = "";
  $("claude-confirm").hidden = false;
  $("claude-notice").scrollIntoView({ block: "nearest" });
}

/** Put the radios and models back to what is in use: nothing changes until Claude's notice is confirmed. */
function resetRewriterChoice() {
  const s = S.settings || {};
  $("claude-confirm").hidden = true;
  for (const r of document.querySelectorAll('input[name="where"]')) r.checked = (r.value === "claude") === !!s.claude_opt_in;
  $("local-model").value = s.local_rewriter || "";
  $("claude-model").value = s.claude_model || "";
}

function leaveSettings() {
  const to = S.backFrom || "list";
  if (to === "list" || (to === "passage" && !S.current) || (to === "phrase" && S.hint == null)) return backToList();
  showView(to);
  if (to === "passage") { renderNav(); renderPassage(); refreshSuggestion(S.current, true); }
  if (to === "phrase") {
    renderNav();
    renderHint();
    if (S.contextJobs.has(S.hint)) pollVersions(S.hint, S.contextJobs.get(S.hint));  // versions being written or ready stay
  }
}

function onSettingsChange(ev) {
  const t = ev.target;
  if (t.name === "where") {
    if (t.value === "claude") return showClaudeConfirm();  // nothing changes until the notice is confirmed
    $("claude-confirm").hidden = true;
    return saveSettings({ rewriter: $("local-model").value });
  }
  if (t.id === "local-model") {
    for (const r of document.querySelectorAll('input[name="where"]')) r.checked = r.value === "local";
    $("claude-confirm").hidden = true;
    return saveSettings({ rewriter: t.value });
  }
  if (t.id === "claude-model") {
    for (const r of document.querySelectorAll('input[name="where"]')) r.checked = r.value === "claude";
    return showClaudeConfirm();
  }
  if (t.name === "sensitivity") {
    S.sensitivity = t.value;
    return viewMessage("settings", "Saved. Takes effect on the next scan.");
  }
  if (t.id === "include-undated") return saveSettings({ include_undated: t.checked });
}

function onSettingsClick(ev) {
  const t = ev.target.closest("button");
  if (!t) return;
  if (t.id === "claude-yes") {
    return saveSettings({ rewriter: $("claude-model").value, acknowledged_notice: true,
      send_excerpts_to_claude: $("claude-excerpts").checked, api_key: $("api-key").value.trim() });
  }
  if (t.id === "claude-no") return resetRewriterChoice();
  if (t.id === "key-change") { $("key-saved").hidden = true; $("key-entry").hidden = false; return $("api-key").focus(); }
  if (t.id === "models-again") return loadModels();
  if (t.id === "clear-marks-settings") return clearAllMarks("settings");
}

// ------------------------------------------------------------------ wiring

function onPassageClick(ev) {
  const t = ev.target.closest("button");
  if (!t || t.disabled) return;
  if (t.dataset.replace !== undefined) return replace(S.current, Number(t.dataset.replace), t);
  if (t.dataset.rescan !== undefined) return rescanPassage(t);
  if (t.dataset.move !== undefined) return moveUp(t.dataset.move);
  if (t.dataset.replaceSet !== undefined) return replaceSet(t.dataset.replaceSet, t);
  if (t.dataset.compareSet !== undefined) {
    const source = t.dataset.compareSet, passage = S.byHash.get(S.current)?.passage;
    const pr = S.passageRw.get(passage?.id)?.pr, offer = source === "whole" ? pr?.whole?.offer : pr?.combo;
    const box = t.closest(".offer")?.querySelector(".compare");
    if (!offer || !box) return;
    const on = !S.compareOpen.has(source);
    if (on) S.compareOpen.add(source); else S.compareOpen.delete(source);
    t.setAttribute("aria-pressed", String(on));
    t.textContent = on ? "Hide comparison" : "Compare";
    box.hidden = !on;
    box.innerHTML = on ? compareHtml(offer, passage) : "";
    return;
  }
  if (t.id === "ask-passage" || t.id === "ask-whole") return askPassage(t.id === "ask-whole");
  if (t.dataset.compare !== undefined) {
    const i = Number(t.dataset.compare), r = S.sugg.get(S.current)?.rewrites?.[i], box = $(`rw-text-${i}`);
    if (!r || !box) return;
    const on = t.getAttribute("aria-pressed") !== "true";
    t.setAttribute("aria-pressed", String(on));
    t.textContent = on ? "Hide comparison" : "Compare with original";
    box.innerHTML = on ? diffHtml(S.byHash.get(S.current).para.text, r.text) : esc(r.text);
    return;
  }
  if (t.dataset.how) return showHow(t.dataset.how);
  if (t.dataset.go) return openPassage(t.dataset.go, { select: true });
  if (t.dataset.nextPassage !== undefined) return goNext();
  if (t.dataset.show !== undefined) { S.stale = false; renderShowing(); return selectParagraph(S.byHash.get(S.current)); }
  if (t.id === "suggest" || t.id === "retry") return askForRewrites();
  if (t.id === "keep" || t.id === "declare") return decide(S.current, t.id === "keep" ? "keep" : "disclose", t);
  if (t.id === "dismiss") return dismiss(S.current);
  if (t.id === "undo-dismiss" || t.id === "undo-dismiss-msg") return undoDismiss(S.current);
}

function onPhraseClick(ev) {
  const t = ev.target.closest("button");
  if (!t || t.disabled) return;
  const k = S.hint;
  if (t.dataset.alt !== undefined) return useAlternative(k, Number(t.dataset.alt), t);
  if (t.id === "phrase-context") return suggestInContext(k);
  if (t.dataset.ctx !== undefined) return useInContext(k, t.dataset.job, Number(t.dataset.ctx), t);
  if (t.dataset.gotoPhrase !== undefined) { S.stale = false; renderHintShowing(); return selectPhrase(k); }
  if (t.dataset.gotoSentence !== undefined) return selectSentence(k);
  if (t.id === "phrase-dismiss") return removeHint(k);
  if (t.dataset.nextHint !== undefined) return goNext();
}

function wire() {
  $("scan").onclick = scan;
  $("try-again").onclick = checkService;
  $("gear").onclick = openSettings;
  $("chip").onclick = openSettings;
  $("back").onclick = backToList;
  $("next").onclick = goNext;
  $("settings-back").onclick = leaveSettings;
  $("s-card").addEventListener("change", onSettingsChange);
  $("s-card").addEventListener("click", onSettingsClick);
  $("tabs").onclick = (ev) => {
    const b = ev.target.closest(".tab");
    if (!b || !S.scan) return;
    S.filter = b.dataset.group;
    renderAll();
    remark();
  };
  $("ready-only").onchange = (ev) => { S.readyOnly = ev.target.checked; renderAll(); };
  $("create-all").onclick = askCreateAll;
  $("all-start").onclick = startAll;
  $("all-cancel").onclick = () => { S.confirmAll = false; renderRun(); $("create-all").focus(); };
  $("all-stop").onclick = stopAll;
  $("view-list").onclick = (ev) => {
    const t = ev.target.closest("button");
    if (!t) return;
    if (t.dataset.type) { S.type = t.dataset.type; S.typePicked = true; S.filter = "all"; renderAll(); return remark(); }
    if (t.dataset.note) return selectNote(t.dataset.note, Number(t.dataset.i));
    if (t.id === "fix-all") return openBulk(t.dataset.kind);
    if (t.id === "clear-marks") return clearAllMarks("list");
    if (t.dataset.phrase !== undefined) return openHint(Number(t.dataset.phrase), { select: true });
    if (t.dataset.hash) return openPassage(t.dataset.hash, { select: true, how: t.dataset.how });
  };
  $("view-passage").onclick = onPassageClick;
  $("view-phrase").onclick = onPhraseClick;
  $("view-dashes").onclick = (ev) => {
    const t = ev.target.closest("button");
    if (!t || t.disabled) return;
    if (t.dataset.back !== undefined) return backToList();
    if (t.id === "dashes-go") return fixAllDashes(t);
    if (t.dataset.gotoPhrase !== undefined) return selectPhrase(Number(t.dataset.gotoPhrase));
  };
  // one rewrite (or version) open at a time; "toggle" does not bubble, so listen on the way down
  for (const id of ["p-card", "h-card"]) {
    $(id).addEventListener("toggle", (ev) => {
      const d = ev.target;
      if (!d.classList?.contains("rewrite") || !d.open) return;
      for (const o of d.parentElement.querySelectorAll(":scope > details.rewrite[open]")) if (o !== d) o.open = false;
    }, true);
  }
}

// ------------------------------------------------------------------ following Word

async function onSelectionChanged() {
  if (!S.scan || S.busy) return;
  if (Date.now() - S.selfSelect < 2000) return;  // the pane selected it: stay on what the author is looking at
  let text;
  try {
    text = await Word.run(async (ctx) => {
      const p = ctx.document.getSelection().paragraphs.getFirst();
      p.load("text");
      await ctx.sync();
      return p.text;
    });
  } catch { return; }  // a place Word cannot report
  const h = await paraHash(text);
  const action = cursorAction({ view: S.view, h, current: S.current, hintHash: S.phrases[S.hint]?.hash,
    flagged: S.byHash.has(h) && !S.dismissed.has(h) });
  if (action === "same") {  // still in what the pane shows (a phrase hint's own paragraph counts, even when flagged)
    if (S.view === "passage" && (S.stale || S.edited)) { S.stale = S.edited = false; renderPassage(); }
    if (S.view === "phrase" && S.stale) { S.stale = false; renderHintShowing(); }
    return;
  }
  if (action === "open") {
    if (shouldFollow({ view: S.view, busy: S.busy, cause: "cursor" })) await openPassage(h);
    return;
  }
  if (S.view === "passage" && S.current) {
    const edited = editedVersionOf(S.byHash.get(S.current)?.para.text, wordText(text));
    if (edited !== S.edited || S.stale !== !edited) { S.edited = edited; S.stale = !edited; renderPassage(); }
  } else if (S.view === "phrase" && S.hint != null && !S.stale) {
    S.stale = true;
    renderHintShowing();
  }
}

async function listenForAnnotations() {
  await Word.run(async (ctx) => {
    ctx.document.onAnnotationClicked.add(async (args) => {
      if (!shouldFollow({ view: S.view, busy: S.busy, cause: "click" })) return;
      if (S.phraseAnn.has(args.id)) return openHint(S.phraseAnn.get(args.id));
      const h = S.hashByAnn.get(args.id);
      if (h) await openPassage(h);
    });
    await ctx.sync();
  });
}

async function checkService() {
  $("try-again").hidden = true;
  try {
    const st = await api("/status");
    if (!st.ready) setSummary(COPY.testMode, "warning");
    else if (!S.scan) setSummary("Ready. Press Scan.");
  } catch {
    setSummary(COPY.serviceDown, "error");
    $("try-again").hidden = false;
    return;
  }
  try { S.settings = await api("/settings"); renderChip(); } catch { /* the chip keeps its default */ }
}

Office.onReady(async () => {
  wire();
  applyTheme();
  updateSaveBanner();
  S.annotations = Office.context.requirements.isSetSupported("WordApi", "1.7");
  if (S.annotations) await listenForAnnotations().catch(() => { S.annotations = false; });
  Office.context.document.addHandlerAsync(Office.EventType.DocumentSelectionChanged, onSelectionChanged);
  await checkService();
});
