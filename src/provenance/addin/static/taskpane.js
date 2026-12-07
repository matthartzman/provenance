// The task pane: scan the open document, underline passages, show suggestions, and swap in a chosen rewrite.
import {
  CARD_TITLE, GROUP_TITLE, alternativeLine, scoreChange, sentenceSpan, usageLine, contextLabel, contextWaitText, decisionText, noRewriteText, cardKey, suggestButton, waitingText, phraseLine, replacedText, pinpointSummary, pinpointText, rewriteProgress, scanStep, scanSummary, MAX_UPLOAD_BYTES, colourFor, groupCounts, joinSlices, nearestIndex, numberLine, paraHash,
  replaceAllowed, rewriteEstimate, rewriteLabel, scanEstimate, moveHash, toBase64, underlined, uploadTooLarge, wordText, clockText,
} from "./logic.mjs";

const API = location.origin + "/api";
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const S = {
  scan: null,            // the last /scan answer
  byHash: new Map(),     // paragraph hash -> { passage, para }
  annIds: new Map(),     // paragraph hash -> [annotation ids]
  hashByAnn: new Map(),  // annotation id -> paragraph hash
  sugg: new Map(),       // paragraph hash -> last /suggestions answer
  fetched: new Set(),    // hashes whose rewrites are ready and already fetched
  dismissed: new Set(),
  filter: "all",
  current: null,         // paragraph hash shown in the detail area
  annotations: false,    // Word supports critique annotations (WordApi 1.7)
  polling: null,
  ticker: null,          // redraws the suggestions timer every second
  rw: null,              // last /progress answer and when it came
  phrases: [],           // phrase hints from the last scan
  paragraphs: [],        // the paragraph texts sent with the last scan
  phraseAnn: new Map(),  // annotation id -> index into S.phrases
  phraseDismissed: new Set(),  // indexes into S.phrases whose mark the author removed
  phraseDone: new Set(),  // indexes into S.phrases already changed to an option
  busy: false,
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
    const err = new Error(data.error || `The service answered ${res.status}.`);
    err.status = res.status;
    throw err;
  }
  return data;
}

// Progress in the status line: a bold step, then the detail, styled apart from the actions.
function setProgress({ head, detail }) {
  const el = $("status");
  el.className = "progress-msg";
  el.innerHTML = `<b>${esc(head)}</b>${esc(detail)}`;
}

function setStatus(text, kind = "muted") {
  const el = $("status");
  el.className = kind;
  el.textContent = text;
}

function setBar(id, percent) {
  const bar = $(id);
  bar.hidden = percent == null;
  if (percent != null) bar.firstElementChild.style.width = `${Math.min(100, Math.max(0, percent))}%`;
}

function watchScan() {
  // Polls the service once a second while a scan runs; returns a function that stops it.
  const sentAt = Date.now();
  const tick = async () => {
    let sp = null;
    try { sp = await api("/scan-progress"); } catch { /* the next tick tries again */ }
    if (stopped) return;
    if (!sp || !["reading", "scoring", "pinpointing", "finishing"].includes(sp.phase)) {  // still uploading, or the last scan's figures
      setProgress(scanStep(null, null, (Date.now() - sentAt) / 1000, !S.scanCount));
      return setBar("scan-bar", 0);
    }
    const est = scanEstimate(sp);
    setProgress(scanStep(sp, est, 0, !S.scanCount));
    setBar("scan-bar", est.percent);
  };
  let stopped = false;
  const timer = setInterval(tick, 1000);
  tick();
  return () => { stopped = true; clearInterval(timer); setBar("scan-bar", null); };
}

function renderRewriteTimer() {
  // Between polls the clock keeps moving: add the seconds since the last answer.
  if (!S.rw) return;
  const { p, at } = S.rw;
  const done = p.ready >= p.total;
  const dt = done ? 0 : (Date.now() - at) / 1000;
  const now = { ...p, elapsed: p.elapsed == null ? null : p.elapsed + dt, running_for: p.running_for == null ? null : p.running_for + dt };
  const r = rewriteProgress(now);
  const el = $("progress"), hint = $("progress-hint");
  el.hidden = !r;
  hint.hidden = !r || !r.hint;
  if (!r) return setBar("rewrite-bar", null);
  el.className = r.done ? "muted" : "progress-msg";
  el.innerHTML = r.done ? esc(r.detail) : `<b>${esc(r.head)}</b>${esc(r.detail)}`;
  hint.textContent = r.hint;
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

async function findParagraph(ctx, entry) {
  const ps = ctx.document.body.paragraphs;
  ps.load("items/text");
  await ctx.sync();
  return locate(ps.items, entry);
}

// ------------------------------------------------------------------ underlines

async function removeMarks(hashes, forget = true) {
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
    if (forget) S.fetched.delete(h);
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
      if (entry.para.replaced) continue;
      if (passage.decision) continue;  // the author answered for this passage: kept or declared  // already swapped for a suggestion: the other marked paragraphs are what is left
      if (!underlined(S.filter, passage.group)) continue;  // only the group button selected is underlined
      const p = await locate(ps.items, entry);
      if (!p) continue;  // its text changed in Word since the scan: no mark rather than a wrong one
      const result = p.insertAnnotations({
        critiques: [{
          colorScheme: colourFor(passage.group),
          start: 0,
          length: p.text.length,
          popupOptions: {
            brandingTextResourceId: "Card.Brand",
            subtitleResourceId: "Card.Subtitle",
            titleResourceId: CARD_TITLE[passage.group],
            suggestions: [],  // Word would swap a card suggestion in without telling the add-in, so it could not be logged
          },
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

// Swap the underlines for the selected group's when a group button is clicked.
let remarking = Promise.resolve();  // one swap at a time, so quick clicks cannot leave two sets of underlines
function remark() {
  remarking = remarking.then(async () => {
    await removeMarks([...S.annIds.keys()], false);
    await removePhraseMarks();
    await mark([...S.byHash.keys()]);
    await markPhrases();
  }).catch((e) => setStatus(`Underlines could not be updated: ${e.message}`, "warning"));
  return remarking;
}

// ------------------------------------------------------------------ scanning

async function scan() {
  if (S.busy) return;
  S.busy = true;
  $("scan").disabled = true;
  try {
    const began = Date.now();
    setProgress(scanStep(null, null, 0, !S.scanCount));
    const [bytes, paragraphs] = await Promise.all([readFileBytes(), readParagraphs()]);
    if (uploadTooLarge(bytes.length)) {
      setStatus(`This document is ${(bytes.length / 1048576).toFixed(0)} MB; the add-in can send up to about ${MAX_UPLOAD_BYTES / 1048576} MB. Split it or scan it with the command line.`, "error");
      return;
    }
    const stopWatching = watchScan();
    let out;
    try {
      out = await api("/scan", {
        docx_b64: toBase64(bytes),
        paragraphs,
        sensitivity: $("sensitivity").value,
        doc_path: Office.context.document.url || "",
      });
    } finally {
      stopWatching();
    }
    await removeMarks([...S.annIds.keys()]);
    await removePhraseMarks();
    S.scan = out;
    S.phrases = out.phrases || [];
    S.paragraphs = paragraphs;
    S.byHash.clear(); S.sugg.clear(); S.fetched.clear(); S.dismissed.clear(); S.phraseDismissed.clear(); S.phraseDone.clear(); S.current = null;
    for (const passage of out.passages) {
      passage.first_score = passage.score;  // where it started, so the panel can show what the author's changes did
      passage.first_group = passage.group;
      for (const para of passage.paragraphs) S.byHash.set(para.hash, { passage, para });
    }
    setProgress(scanStep({ phase: "marking" }, null, 0, !S.scanCount));
    renderAll();
    await mark([...S.byHash.keys()]);
    await markPhrases();
    S.scanCount = (S.scanCount || 0) + 1;
    const when = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    setStatus(scanSummary(out.passages, (Date.now() - began) / 1000, S.scanCount, out.rewrites_on_request) + ` Finished at ${when}.`
      + (S.annotations ? "" : " (Underlines need a newer Word; use the list below.)"));
    startPolling();
  } catch (e) {
    setStatus(e.message.includes("Failed to fetch") ? "The local service is not running. Start it with: uv run provenance serve" : e.message, "error");
  } finally {
    S.busy = false;
    $("scan").disabled = false;
  }
}

// ------------------------------------------------------------------ rendering

function renderAll() {
  const out = S.scan;
  $("scan").textContent = "Rescan";
  const c = groupCounts(out.passages, out.tables);
  $("groups").hidden = false;
  $("count-all").textContent = out.passages.length;
  for (const g of ["strong", "mild", "weak"]) {
    $(`count-${g}`).textContent = c[g];
    $(`range-${g}`).textContent = out.ranges[g] ? `${out.ranges[g]} more common in AI text` : "";
  }
  $("count-phrases").textContent = S.phrases.length;
  $("tables").textContent = c.tables ? `Tables (untested): ${c.tables} passage(s) listed in the service only; not marked.` : "";
  for (const b of document.querySelectorAll(".group")) {
    b.classList.toggle("active", b.dataset.group === S.filter);
    b.setAttribute("aria-pressed", String(b.dataset.group === S.filter));
  }
  renderList();
  const um = out.unmatched || [];
  $("unmatched").hidden = !um.length;
  $("unmatched").innerHTML = um.length ? `Could not mark ${um.length} paragraph(s) (their text differs in Word): ` + um.slice(0, 5).map((u) => `"${esc(u.excerpt)}..."`).join("; ") : "";
  if (S.current) renderDetail(S.current);
}

function phraseContext(hit) {
  const text = S.paragraphs[hit.word_index] || "";
  const a = Math.max(0, hit.start - 60), b = Math.min(text.length, hit.start + hit.length + 60);
  return `${a > 0 ? "..." : ""}${esc(text.slice(a, hit.start))}<span class="phrase-hit">${esc(text.slice(hit.start, hit.start + hit.length))}</span>${esc(text.slice(hit.start + hit.length, b))}${b < text.length ? "..." : ""}`;
}

function renderList() {
  if (S.filter === "phrases") {
    const dashes = S.phrases.filter((h, k) => h.phrase === "em_dash" && !S.phraseDismissed.has(k)).length;
    $("list").innerHTML = (dashes ? `<button id="fix-dashes" title="Each dash gets the first option shown for it; Undo in Word reverses it">Fix all ${dashes} em dash${dashes === 1 ? "" : "es"} at once</button>` : "")
      + S.phrases.map((hit, i) => `<div class="item phrases${S.phraseDone.has(i) ? " done" : ""}" data-phrase="${i}" role="button" tabindex="0">
      <span class="meta">${esc(phraseLine(hit))}</span><span class="excerpt">${phraseContext(hit)}</span></div>`).join("")
      || `<p class="muted">${S.scan.phrases_ready === false ? "Phrase hints need your own writing samples (calibration/sources.yaml) and the AI samples; they load when the service starts." : "No stock AI phrasing found."}</p>`;
    return;
  }
  const items = S.scan.passages.filter((p) => S.filter === "all" || p.group === S.filter || p.first_group === S.filter);
  $("list").innerHTML = items.map((p) => {
    const first = p.paragraphs.find((x) => x.key !== false) || p.paragraphs[0];
    const excerpt = first ? first.text.slice(0, 140) + (first.text.length > 140 ? "..." : "") : "(could not be found in Word)";
    const cleared = p.group === "cleared";
    return `<div class="item ${esc(p.group)}" data-hash="${esc(first?.hash || "")}" role="button" tabindex="0">
      <span class="meta">${p.decision === "kept" ? "Kept · " : p.decision === "disclosed" ? "Declared AI-assisted · " : ""}${cleared ? "Cleared after your replacement" : esc(GROUP_TITLE[p.group])} · ${esc(numberLine(p))}${p.section ? " · " + esc(p.section) : ""}${pinpointSummary(p) ? " · " + esc(pinpointSummary(p)) : ""}${scoreChange(p) ? `<span class="change">${esc(scoreChange(p))}</span>` : ""}</span>
      <span class="excerpt">${esc(excerpt)}</span></div>`;
  }).join("") || `<p class="muted">Nothing in this group.</p>`;
}

function paragraphNav(passage, hash) {
  const i = passage.paragraphs.findIndex((x) => x.hash === hash);
  if (passage.paragraphs.length < 2) return "";
  const prev = passage.paragraphs[i - 1], next = passage.paragraphs[i + 1];
  return `<div class="detail-actions">
    ${prev ? `<button data-go="${esc(prev.hash)}">Previous paragraph</button>` : ""}
    <span class="muted">Paragraph ${i + 1} of ${passage.paragraphs.length} in this passage${passage.paragraphs[i]?.replaced ? " (replaced)" : passage.paragraphs[i]?.key === false ? "" : " (marked)"}</span>
    ${next ? `<button data-go="${esc(next.hash)}">Next paragraph</button>` : ""}</div>`;
}

function renderDetail(hash) {
  const entry = S.byHash.get(hash);
  const el = $("detail");
  if (!entry) { el.hidden = true; return; }
  S.current = hash;
  const { passage } = entry;
  const s = S.sugg.get(hash);
  const reason = (passage.reasons || [])[0];
  let body = "";
  if (passage.group === "cleared") {
    body = `<p>This passage now scores below the cut-off. Lower on this detector only.</p>`;
  } else if (passage.decision) {
    body = `<p class="muted">${esc(decisionText(passage.decision))} You can change your answer below.</p>`;
  } else if (entry.para.replaced) {
    body = `<p class="muted">You replaced this paragraph with a suggested rewrite. To lower the passage further, rewrite another marked paragraph.</p>`;
  } else if (!s || s.state === "unknown") {
    body = `<p class="muted">Loading suggestions...</p>`;
  } else if (s.state === "on_request") {
    const b = suggestButton(s);
    body = `<button id="suggest" class="primary">${esc(b.label)}</button><p class="muted">${esc(b.note)}</p>`;
  } else if (s.state === "pending" || s.state === "running") {
    body = `<p class="waiting">${esc(waitingText(s))}</p>`;
  } else if (s.state === "unavailable") {
    body = `<p class="error">${esc(s.reason)}</p><button id="retry">Try again</button>`;
  } else if (!s.rewrites.length) {
    body = `<p class="muted">${esc(noRewriteText(passage, s.refused || []))}</p>`;
  } else {
    body = s.rewrites.map((r, i) => `<div class="rewrite">
      <div class="text">${esc(r.text)}</div>
      <div class="label">${esc(rewriteLabel(r, passage.score))} <span class="caveat">Lower on this detector only.</span></div>
      <div class="actions"><button class="primary" data-replace="${i}">Replace</button></div></div>`).join("");
  }
  el.hidden = false;
  el.innerHTML = `
    <h2 id="detail-title" tabindex="-1">${esc(passage.group === "cleared" ? "Cleared" : GROUP_TITLE[passage.group] + " resemblance to AI text")}</h2>
    <div class="number">${esc(numberLine(passage))}</div>
    ${reason ? `<div class="reason">Why: ${esc(reason)}</div>` : ""}
    ${scoreChange(passage) ? `<div class="change">${esc(scoreChange(passage))}</div>` : ""}
    ${passage.group !== "cleared" && !entry.para.replaced && pinpointText(entry.para, passage) ? `<div class="reason">${esc(pinpointText(entry.para, passage))}</div>` : ""}
    ${paragraphNav(passage, hash)}
    ${body}
    <div id="detail-msg" aria-live="polite"></div>
    ${passage.tip ? `<div class="tip"><b>Edit it yourself:</b> ${esc(passage.tip)}</div>` : ""}
    ${phrasesIn(entry.para) ? `<div class="reason">Phrasing common in AI text here: ${phrasesIn(entry.para)}</div>` : ""}
    <div class="detail-actions decide">
      <button id="keep" title="Your own writing: recorded, and listed as kept in the disclosure report">Keep: my own writing</button>
      <button id="declare" title="Written with an AI tool: recorded, and listed as AI-assisted in the disclosure report">Declare AI-assisted</button>
      <button id="dismiss" title="Hide the underline for now; nothing is recorded">Dismiss</button></div>`;
  S.cardShown = cardKey(s);
  scheduleDetailPoll(hash);
}

/** One poll for the open card: while its rewrites are being written, look again every 5 seconds. */
function scheduleDetailPoll(hash) {
  clearTimeout(S.detailTimer);
  const s = S.sugg.get(hash);
  if (s && (s.state === "pending" || s.state === "running")) S.detailTimer = setTimeout(() => S.current === hash && refreshSuggestion(hash, true), 5000);
}

function detailMessage(text, kind = "error") {
  const m = $("detail-msg");
  if (m) { m.className = kind; m.textContent = text; m.scrollIntoView({ block: "nearest" }); }
}

async function refreshSuggestion(hash, rerender = false) {
  if (!S.scan) return;
  try {
    const s = await api(`/suggestions?scan_id=${encodeURIComponent(S.scan.scan_id)}&hash=${encodeURIComponent(hash)}`);
    S.sugg.set(hash, s);
    if (s.state === "ready") S.fetched.add(hash);
  } catch (e) {
    if (e.status === 410) setStatus("The service restarted, so this scan expired; press Rescan.", "error");
  }
  if (rerender && S.current === hash) {
    if (cardKey(S.sugg.get(hash)) !== S.cardShown) renderDetail(hash);  // unchanged: leave focus and messages alone
    else scheduleDetailPoll(hash);
  }
}

async function show(hash, select = false) {
  if (!S.byHash.has(hash)) return;
  if (select) {
    await Word.run(async (ctx) => {
      const p = await findParagraph(ctx, S.byHash.get(hash));
      if (p) { p.select("Start"); await ctx.sync(); }
    }).catch(() => {});
  }
  renderDetail(hash);
  $("detail").scrollIntoView({ block: "start" });  // the card opens above the list: bring it into view
  $("detail-title")?.focus({ preventScroll: true });
  await refreshSuggestion(hash, true);
  if (S.sugg.get(hash)?.state === "pending") {  // the paragraph the author is looking at goes to the front of the queue
    try { await api("/prioritise", { scan_id: S.scan.scan_id, hash }); await refreshSuggestion(hash, true); } catch { /* the queue still gets to it */ }
  }
}

// ------------------------------------------------------------------ replace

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

async function afterReplace(hash, entry, res) {
  const before = entry.passage.score;
  await removeMarks(entry.passage.paragraphs.map((x) => x.hash));
  entry.para.replaced = true;
  entry.passage.progress = res.progress;
  S.byHash.delete(hash);
  entry.para.hash = res.new_hash;
  entry.para.text = res.text;
  entry.passage.score = res.score;
  entry.passage.group = res.group || "cleared";
  S.byHash.set(res.new_hash, entry);
  S.sugg.delete(hash);
  if (res.group) await mark(entry.passage.paragraphs.map((x) => x.hash));
  renderAll();
  renderDetail(res.new_hash);
  detailMessage(replacedText(res, before), "muted");
}

// Grey out the panel's action buttons while one of them works, and say what it is doing; returns the undo.
function busy(btn, text) {
  const all = [...document.querySelectorAll("#detail .actions button")];
  const was = btn?.textContent;
  for (const b of all) b.disabled = true;
  if (btn) btn.textContent = text;
  return () => { for (const b of all) b.disabled = false; if (btn) btn.textContent = was; };
}

async function replace(hash, index, btn) {
  const entry = S.byHash.get(hash);
  if (!entry || !S.scan) return;
  if (!Office.context.document.url) { detailMessage("Save the document first, so the review log knows which file the replacement belongs to."); return; }
  const done = busy(btn, "Replacing...");
  detailMessage("Replacing, then rescoring the passage...", "waiting");
  try {
    await Word.run(async (ctx) => {
      const p = await findParagraph(ctx, entry);
      if (!p) { detailMessage("This paragraph changed since the scan; Rescan."); return; }
      const current = wordText(p.text);
      const check = replaceAllowed({ ...(await countBlockers(ctx, p)), currentHash: await paraHash(current), scannedHash: hash });
      if (!check.ok) { detailMessage(check.why); return; }
      const res = await api("/replace", {
        scan_id: S.scan.scan_id, passage_id: entry.passage.id, hash, current_text: current, rewrite_index: index,
      });
      p.insertText(res.text, "Replace");
      await ctx.sync();
      await afterReplace(hash, entry, res);
    });
  } catch (e) {
    detailMessage(e.message);
  } finally {
    done();  // a no-op on success: the detail was drawn again
  }
}

async function decide(hash, decision) {
  const entry = S.byHash.get(hash);
  if (!entry || !S.scan) return;
  if (!Office.context.document.url) { detailMessage("Save the document first, so the review log knows which file the answer belongs to."); return; }
  try {
    const res = await api("/decide", { scan_id: S.scan.scan_id, passage_id: entry.passage.id, decision });
    entry.passage.decision = res.status;
    await removeMarks(entry.passage.paragraphs.map((x) => x.hash), false);
    renderAll();
    detailMessage(decisionText(res.status), "muted");
  } catch (e) {
    detailMessage(e.message);
  }
}

// ------------------------------------------------------------------ phrase hints

function phrasesIn(para) {
  return S.phrases.filter((h) => h.word_index === para.word_index && h.hash === para.hash)
    .map((h) => esc(phraseLine(h))).join("; ");
}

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
  if (!S.annotations || !S.phrases.length || !underlined(S.filter, "phrases")) return;
  await Word.run(async (ctx) => {
    const ps = ctx.document.body.paragraphs;
    ps.load("items/text");
    await ctx.sync();
    const hashes = await Promise.all(ps.items.map((p) => paraHash(p.text)));
    const byPara = new Map();
    S.phrases.forEach((hit, k) => {
      if (S.phraseDismissed.has(k)) return;
      const i = nearestIndex(hashes, hit.hash, hit.word_index);
      if (i < 0) return;  // edited since the scan: no mark rather than a wrong one
      if (!byPara.has(i)) byPara.set(i, []);
      byPara.get(i).push(k);
    });
    const pending = [];
    for (const [i, ks] of byPara) {
      const critiques = ks.map((k) => ({
        colorScheme: "Blue", start: S.phrases[k].start, length: S.phrases[k].length,
        popupOptions: { brandingTextResourceId: "Card.Brand", subtitleResourceId: "Card.PhraseSubtitle", titleResourceId: "Card.Phrase",
          suggestions: (S.phrases[k].alternatives || []).map((a) => a.text) },  // a plain swap from the list: nothing to log
      }));
      pending.push([ks, ps.items[i].insertAnnotations({ critiques })]);
    }
    await ctx.sync();
    for (const [ks, result] of pending) (result.value || []).forEach((id, j) => S.phraseAnn.set(id, ks[j]));
  }).catch((e) => setStatus(`Phrase hints could not be underlined: ${e.message}`, "warning"));
}

async function showPhrase(k, select) {
  const hit = S.phrases[k];
  if (!hit) return;
  S.current = null;
  const el = $("detail");
  el.hidden = false;
  el.innerHTML = `
    <h2>Phrasing common in AI text</h2>
    <div class="number">${esc(phraseLine(hit))}</div>
    <p class="goto" data-goto-phrase="${k}" title="Show it in the document">${phraseContext(hit)}</p>
    <div id="phrase-msg"></div>
    <div class="tip">A hint, not a finding: people use these too. Keep it if it is how you write; otherwise say it your own way.</div>
    ${(hit.alternatives || []).length ? `<h3>Plainer options</h3>` + hit.alternatives.map((a, i) => `<div class="rewrite">
      <div class="text">${esc(a.text.trim() ? a.text : JSON.stringify(a.text))}</div>
      <div class="label">${esc(alternativeLine(a))}</div>
      <div class="actions"><button class="primary" data-alt="${i}" data-phrase-k="${k}">Use</button></div></div>`).join("")
      : `<p class="muted">No listed option for this one: it needs the sentence rewritten.</p>`}
    <h3>In context</h3>
    <div id="context"><button id="phrase-context" data-phrase-k="${k}" title="The rewriter writes this sentence three ways, in your style; a version you use is recorded in the review log">Suggest in context</button></div>
    <div class="detail-actions"><button id="phrase-dismiss">Remove this mark</button></div>`;
  $("phrase-dismiss").onclick = async () => {
    const ids = [...S.phraseAnn].filter(([, v]) => v === k).map(([id]) => id);
    await Word.run(async (ctx) => { for (const id of ids) ctx.document.getAnnotationById(id).delete(); await ctx.sync(); }).catch(() => {});
    for (const id of ids) S.phraseAnn.delete(id);
    S.phraseDismissed.add(k);
    el.hidden = true;
  };
  if (select) await selectPhrase(k);
}

function phraseMessage(text, kind = "error") {
  const m = $("phrase-msg");
  if (m) { m.className = kind; m.textContent = text; } else setStatus(text, kind);
}

// Selecting text in Word from the panel must not make the panel jump to the passage holding it.
async function selectInWord(pick) {
  S.selfSelect = Date.now();
  await Word.run(async (ctx) => {
    const r = await pick(ctx);
    if (!r) return;
    r.select();
    await ctx.sync();
  }).catch(() => {});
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

async function dropPhraseMarks(ks) {
  const ids = [...S.phraseAnn].filter(([, v]) => ks.includes(v)).map(([id]) => id);
  await Word.run(async (ctx) => { for (const id of ids) ctx.document.getAnnotationById(id).delete(); await ctx.sync(); }).catch(() => {});
  for (const id of ids) S.phraseAnn.delete(id);
  for (const k of ks) S.phraseDismissed.add(k);
}

// Swap a listed alternative in for the marked words. Not logged: a dictionary swap is not AI-written text.
// Swap a listed option in for the marked words in Word, and move the other marks in that paragraph with the text.
async function swapAlternative(k, i, select = true) {
  const hit = S.phrases[k], alt = hit?.alternatives?.[i];
  if (!alt) throw new Error("No such option.");
  S.selfSelect = Date.now();
  await Word.run(async (ctx) => {
      const found = await phraseOccurrence(ctx, hit, k);
      if (!found) throw new Error("Could not find these words in the document: they changed since the scan. Rescan.");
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

const changedText = (alt) => `Changed to "${alt.text.trim() || alt.text}" (selected in the document). Rescan to see the passage's new score.`;

async function useAlternative(k, i, btn) {
  const done = busy(btn, "Changing...");
  try {
    const alt = await swapAlternative(k, i);
    $("detail").innerHTML = `<p class="muted">${esc(changedText(alt))}</p>`;
    renderList();
  } catch (e) {
    done();
    phraseMessage(e.message);
  }
}

// One change for the whole document: every em dash still marked gets the punctuation its sentence needs (its first option).
async function fixAllDashes(btn) {
  const ks = S.phrases.map((h, k) => k).filter((k) => S.phrases[k].phrase === "em_dash" && !S.phraseDismissed.has(k) && S.phrases[k].alternatives?.length);
  if (btn) { btn.disabled = true; btn.textContent = `Changing ${ks.length} dashes...`; }
  let changed = 0;
  const missed = [];
  for (const k of ks) {
    try { await swapAlternative(k, 0, false); changed++; } catch { missed.push(k); }
  }
  renderList();
  setStatus(`Changed ${changed} em dash${changed === 1 ? "" : "es"}, each to the punctuation its sentence needs.`
    + (missed.length ? ` ${missed.length} could not be found (their paragraphs changed); Rescan.` : "") + " Use Undo in Word to reverse.");
}

// ------------------------------------------------------------------ rollover options for a phrase in the list

let popTimer = null;
function hidePopSoon() { clearTimeout(popTimer); popTimer = setTimeout(() => { $("pop").hidden = true; S.popFor = null; }, 300); }

function showPop(item) {
  clearTimeout(popTimer);
  const k = Number(item.dataset.phrase), hit = S.phrases[k];
  if (!hit || S.popFor === k) return;
  S.popFor = k;
  const pop = $("pop");
  const alts = hit.alternatives || [];
  pop.innerHTML = `<div class="muted">${esc(phraseLine(hit))}</div>`
    + (S.phraseDone.has(k) ? `<p class="muted">Changed.</p>`
      : alts.length ? alts.map((a, i) => `<div class="pop-alt"><span class="text">${esc(a.text.trim() ? a.text : JSON.stringify(a.text))}</span>
          <button class="primary" data-pop-alt="${i}" data-phrase-k="${k}">Use</button><div class="label">${esc(alternativeLine(a))}</div></div>`).join("")
        : `<p class="muted">No listed option: click it for versions written in context.</p>`)
    + `<div class="muted">Click the item to see it in the document and get versions written in context.</div>`;
  const r = item.getBoundingClientRect();
  pop.style.top = `${r.bottom + window.scrollY + 2}px`;
  pop.hidden = false;
}

// ------------------------------------------------------------------ in-context suggestions for a phrase hint

async function suggestInContext(k) {
  const hit = S.phrases[k];
  const box = $("context");
  if (!hit || !box || !S.scan) return;
  selectSentence(k);  // the sentence being rewritten, selected in the document
  box.innerHTML = `<p class="waiting">Starting...</p>`;
  let job;
  try {
    job = (await api("/phrase-suggest", { scan_id: S.scan.scan_id, word_index: hit.word_index, hash: hit.hash,
      start: hit.start, length: hit.length, phrase: hit.phrase })).job;
  } catch (e) { box.innerHTML = `<p class="error">${esc(e.message)}</p>`; return; }
  S.contextFor = k;
  const tick = async () => {
    if (S.contextFor !== k || !$("context")) return;  // the author moved on to something else
    let r;
    try { r = await api(`/phrase-suggest?job=${encodeURIComponent(job)}`); } catch (e) { $("context").innerHTML = `<p class="error">${esc(e.message)}</p>`; return; }
    if (r.state === "running") {
      $("context").innerHTML = `<p class="waiting">${esc(contextWaitText(r))}. If paragraph rewrites are running, this waits for the current one.</p>`;
      setTimeout(tick, 1000);
      return;
    }
    if (r.state !== "ready" || !r.versions.length) { $("context").innerHTML = `<p class="muted">${esc(r.reason || "No version came back.")}</p>`; return; }
    $("context").innerHTML = r.versions.map((v, i) => `<div class="rewrite">
      <div class="text goto" data-goto-sentence="${k}" title="Show the sentence in the document">${esc(v.text)}</div>
      <div class="label">${esc(contextLabel(v))} <span class="caveat">Written by ${esc(r.rewriter)}; recorded in the review log if used.</span></div>
      <div class="actions"><button class="primary" data-ctx="${i}" data-job="${esc(job)}" data-phrase-k="${k}">Use</button></div></div>`).join("");
  };
  tick();
}

async function useInContext(k, job, i, btn) {
  const hit = S.phrases[k];
  if (!hit || !S.scan) return;
  if (!Office.context.document.url) { phraseMessage("Save the document first, so the review log knows which file the change belongs to."); return; }
  const done = busy(btn, "Changing...");
  try {
    let res;
    await Word.run(async (ctx) => {
      const found = await phraseRange(ctx, hit);
      if (!found) throw new Error("This paragraph changed since the scan; Rescan.");
      const current = wordText(found.p.text);
      const check = replaceAllowed({ ...(await countBlockers(ctx, found.p)), currentHash: await paraHash(current), scannedHash: hit.hash });
      if (!check.ok) throw new Error(check.why);
      res = await api("/phrase-replace", { scan_id: S.scan.scan_id, job, index: i, current_text: current });
      found.p.insertText(res.paragraph, "Replace");
      await ctx.sync();
    });
    // every mark in this paragraph has moved: drop them rather than leave them in the wrong place
    const gone = S.phrases.map((h, j) => [h, j]).filter(([h]) => h.word_index === hit.word_index && h.hash === hit.hash).map(([, j]) => j);
    const ids = [...S.phraseAnn].filter(([, v]) => gone.includes(v)).map(([id]) => id);
    await Word.run(async (ctx) => { for (const id of ids) ctx.document.getAnnotationById(id).delete(); await ctx.sync(); }).catch(() => {});
    for (const id of ids) S.phraseAnn.delete(id);
    for (const j of gone) S.phraseDismissed.add(j);
    S.paragraphs[hit.word_index] = res.paragraph;
    let message = "Changed. Recorded in the review log.";
    const entry = [...S.byHash.values()].find((x) => x.para.word_index === hit.word_index);
    if (entry && res.passage_id) {
      const before = entry.passage.score;
      await removeMarks(entry.passage.paragraphs.map((x) => x.hash), false);
      S.byHash.delete(entry.para.hash);
      entry.para.hash = res.new_hash;
      entry.para.text = res.paragraph;
      entry.passage.score = res.score;
      entry.passage.group = res.group || "cleared";
      entry.passage.progress = res.progress;
      S.byHash.set(res.new_hash, entry);
      if (res.group) await mark(entry.passage.paragraphs.map((x) => x.hash));
      renderAll();
      message = replacedText(res, before);
    }
    $("detail").innerHTML = `<p class="muted">${esc(message)}</p>`;
  } catch (e) {
    done();
    const box = $("context");
    if (box) box.insertAdjacentHTML("beforeend", `<p class="error">${esc(e.message)}</p>`);
    else setStatus(e.message, "error");
  }
}

// ------------------------------------------------------------------ background refresh

function startPolling() {
  clearInterval(S.polling);
  clearInterval(S.ticker);
  const poll = async () => {
    if (!S.scan) return;
    try {
      const p = await api("/progress");
      S.rw = { p, at: Date.now() };
      renderRewriteTimer();
      // fetch rewrites as they become ready, a few at a time, so the panel has them when a passage is opened
      const waiting = [...S.byHash.keys()].filter((h) => !S.fetched.has(h) && !S.dismissed.has(h) && S.byHash.get(h).passage.group !== "weak" && S.byHash.get(h).para.key !== false && !S.byHash.get(h).para.replaced
        && !["unavailable"].includes(S.sugg.get(h)?.state) && !(S.sugg.get(h)?.state === "ready" && !S.sugg.get(h).rewrites.length));
      for (const h of waiting.slice(0, 4)) await refreshSuggestion(h, S.current === h);
      if (p.total && p.ready >= p.total && !waiting.length) { clearInterval(S.polling); clearInterval(S.ticker); }
    } catch { /* the next tick tries again */ }
  };
  S.polling = setInterval(poll, 5000);
  S.ticker = setInterval(renderRewriteTimer, 1000);  // the clock moves every second between polls
  poll();
}

// ------------------------------------------------------------------ settings

async function openSettings() {
  const panel = $("settings");
  panel.hidden = !panel.hidden;
  if (panel.hidden) return;
  panel.scrollIntoView({ block: "start" });
  $("rewriter").focus({ preventScroll: true });
  try {
    const s = await api("/settings");
    $("include-undated").checked = s.include_undated;
    $("claude-notice").textContent = s.claude_notice;
    S.settings = s;
    await loadModels(s.claude_opt_in ? s.claude_model : s.local_rewriter);
    settingsMessage(s);
  } catch (e) { settingsMessage(null, e.message); }
}

function settingsMessage(s, error = "", saved = false) {
  const m = $("settings-msg");
  m.className = error ? "error" : "muted";
  m.textContent = error || `${saved ? "Saved. " : ""}Rewrites come from ${s.rewriter}.`
    + (s.key_rejected ? " Anthropic refused your API key: choose a Claude model again to enter it." : "")
    + (s.excerpts_ready ? "" : " Your style examples are still loading.")
    + (usageLine(s.claude_usage) ? " " + usageLine(s.claude_usage) : "");
}

// One list: the models installed in Ollama (nothing leaves the PC), then Claude (sends text to Anthropic).
async function loadModels(current) {
  const sel = $("rewriter");
  try {
    const m = await api("/models");
    S.models = m.models;
    const opts = (kind) => m.models.filter((x) => x.kind === kind).map((x) => `<option value="${esc(x.name)}">${esc(x.label)}</option>`).join("");
    const missing = m.models.some((x) => x.name === current) ? "" : `<option value="${esc(current)}">${esc(current)}${m.error ? "" : " (not installed in Ollama)"}</option>`;
    sel.innerHTML = `<optgroup label="On this PC: nothing leaves it">${missing}${opts("local")}</optgroup>`
      + `<optgroup label="Claude: sends text to Anthropic, paid per use">${opts("claude")}</optgroup>`;
    sel.value = current;
    S.rewriterNow = current;
    $("models-msg").textContent = m.error || "";
  } catch (e) { $("models-msg").textContent = e.message; }
}

async function saveSettings(body) {
  try {
    const s = await api("/settings", body);
    S.settings = s;
    S.rewriterNow = s.claude_opt_in ? s.claude_model : s.local_rewriter;
    $("claude-confirm").hidden = true;
    $("api-key").value = "";
    settingsMessage(s, "", true);
    return true;
  } catch (e) {
    settingsMessage(null, e.message);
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
}

async function onRewriterChange() {
  const choice = S.models?.find((x) => x.name === $("rewriter").value);
  if (choice?.kind === "claude") return showClaudeConfirm();  // nothing changes until the caveats are confirmed
  $("claude-confirm").hidden = true;
  if (!(await saveSettings({ rewriter: $("rewriter").value }))) $("rewriter").value = S.rewriterNow;
}

// ------------------------------------------------------------------ wiring

function wire() {
  $("scan").onclick = scan;
  $("clear").onclick = async () => { await removeMarks([...S.annIds.keys()]); await removePhraseMarks(); setStatus("Marks removed from the document. Choose a group above to show them again."); };
  $("settings-toggle").onclick = openSettings;
  $("rewriter").onchange = onRewriterChange;
  $("include-undated").onchange = () => saveSettings({ include_undated: $("include-undated").checked });
  $("key-change").onclick = () => { $("key-saved").hidden = true; $("key-entry").hidden = false; $("api-key").focus(); };
  $("claude-yes").onclick = () => saveSettings({ rewriter: $("rewriter").value, acknowledged_notice: true,
    send_excerpts_to_claude: $("claude-excerpts").checked, api_key: $("api-key").value.trim() });
  $("claude-no").onclick = () => { $("claude-confirm").hidden = true; $("rewriter").value = S.rewriterNow; };
  $("groups").onclick = (ev) => {
    const b = ev.target.closest(".group");
    if (!b || !S.scan) return;
    S.filter = b.dataset.group;
    renderAll();
    remark();
  };
  $("list").onmouseover = (ev) => { const item = ev.target.closest(".item.phrases"); if (item) showPop(item); };
  $("list").onmouseout = (ev) => { if (ev.target.closest(".item.phrases") && !ev.relatedTarget?.closest?.("#pop, .item.phrases")) hidePopSoon(); };
  $("pop").onmouseenter = () => clearTimeout(popTimer);
  $("pop").onmouseleave = hidePopSoon;
  $("pop").onclick = async (ev) => {
    const t = ev.target;
    if (t.dataset.popAlt === undefined || t.disabled) return;
    const k = Number(t.dataset.phraseK);
    t.disabled = true; t.textContent = "Changing...";
    try { const alt = await swapAlternative(k, Number(t.dataset.popAlt)); $("pop").innerHTML = `<p class="muted">${esc(changedText(alt))}</p>`; renderList(); }
    catch (e) { t.disabled = false; t.textContent = "Use"; $("pop").insertAdjacentHTML("beforeend", `<p class="error">${esc(e.message)}</p>`); }
  };
  $("list").onkeydown = (ev) => {  // list items open with Enter or Space, as buttons do
    const item = ev.target.closest?.(".item");
    if (item && ev.target === item && (ev.key === "Enter" || ev.key === " ")) { ev.preventDefault(); item.click(); }
  };
  $("list").onclick = (ev) => {
    if (ev.target.id === "fix-dashes") return fixAllDashes(ev.target);
    const item = ev.target.closest(".item");
    if (item?.dataset.phrase !== undefined) return showPhrase(Number(item.dataset.phrase), true);
    if (item?.dataset.hash) show(item.dataset.hash, true);
  };
  $("detail").onclick = async (ev) => {
    const t = ev.target;
    if (t.disabled) return;
    if (t.dataset.alt !== undefined) return useAlternative(Number(t.dataset.phraseK), Number(t.dataset.alt), t);
    if (t.id === "phrase-context") return suggestInContext(Number(t.dataset.phraseK));
    if (t.dataset.ctx !== undefined) return useInContext(Number(t.dataset.phraseK), t.dataset.job, Number(t.dataset.ctx), t);
    if (t.dataset.replace !== undefined) return replace(S.current, Number(t.dataset.replace), t);
    const go = t.closest("[data-goto-phrase], [data-goto-sentence]");
    if (go?.dataset.gotoPhrase !== undefined) return selectPhrase(Number(go.dataset.gotoPhrase));
    if (go?.dataset.gotoSentence !== undefined) return selectSentence(Number(go.dataset.gotoSentence));
    if (t.dataset.go) return show(t.dataset.go, true);
    if (t.id === "suggest" || t.id === "retry") {
      try { await api("/prioritise", { scan_id: S.scan.scan_id, hash: S.current }); } catch (e) { return detailMessage(e.message); }
      startPolling();  // a Weak paragraph joins the queue: keep its timer running
      return refreshSuggestion(S.current, true);
    }
    if (t.id === "keep" || t.id === "declare") return decide(S.current, t.id === "keep" ? "keep" : "disclose");
    if (t.id === "dismiss") {
      const h = S.current;
      S.dismissed.add(h);
      await removeMarks([h]);
      $("detail").hidden = true;
      S.current = null;
    }
  };
}

async function onSelectionChanged() {
  if (!S.scan) return;
  if (Date.now() - (S.selfSelect || 0) < 2000) return;  // the panel selected it: stay on what the author is looking at
  try {
    const text = await Word.run(async (ctx) => {
      const p = ctx.document.getSelection().paragraphs.getFirst();
      p.load("text");
      await ctx.sync();
      return p.text;
    });
    const h = await paraHash(text);
    if (h !== S.current && S.byHash.has(h) && !S.dismissed.has(h)) await show(h, false);  // updates the panel only
  } catch { /* selection in a place Word cannot report */ }
}

async function listenForAnnotations() {
  await Word.run(async (ctx) => {
    ctx.document.onAnnotationClicked.add(async (args) => {
      if (S.phraseAnn.has(args.id)) return showPhrase(S.phraseAnn.get(args.id), false);
      const h = S.hashByAnn.get(args.id);
      if (h) await show(h, false);
    });
    await ctx.sync();
  });
}

Office.onReady(async () => {
  wire();
  S.annotations = Office.context.requirements.isSetSupported("WordApi", "1.7");
  if (S.annotations) await listenForAnnotations().catch(() => { S.annotations = false; });
  Office.context.document.addHandlerAsync(Office.EventType.DocumentSelectionChanged, onSelectionChanged);
  try {
    const st = await api("/status");
    setStatus(st.ready ? "Ready. Press Scan." : "The service is running without the detector (test mode). Restart it with: uv run provenance serve", st.ready ? "muted" : "warning");
  } catch {
    setStatus("The local service is not running. Start it with: uv run provenance serve", "error");
  }
});
