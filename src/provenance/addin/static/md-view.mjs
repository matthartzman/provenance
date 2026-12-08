// The check page's left side: the file as a reader would see it, with the panel's underlines, and the bar above it.

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// formatting is shown, but a link is never followed from here
const TAGS = { bold: ["<b>", "</b>"], italic: ["<i>", "</i>"], strike: ["<s>", "</s>"], code: ["<code>", "</code>"], link: ['<span class="link">', "</span>"] };

function textHtml(item, annotations) {
  const text = item.text;
  const marks = annotations.filter((a) => a.index === item.index && item.index != null)
    .map((a) => ({ start: a.start, end: a.start + a.length, id: a.id, colour: a.colour }))
    .sort((a, b) => (b.end - b.start) - (a.end - a.start));  // the shortest goes innermost, so a click finds it
  const cuts = [...new Set([0, text.length, ...[...item.spans, ...marks].flatMap((s) => [s.start, s.end])])]
    .filter((n) => n >= 0 && n <= text.length).sort((a, b) => a - b);
  return cuts.slice(0, -1).map((from, i) => {
    const to = cuts[i + 1], covers = (s) => s.start <= from && s.end >= to;
    let html = esc(text.slice(from, to));
    for (const s of item.spans.filter(covers)) if (TAGS[s.kind]) html = TAGS[s.kind][0] + html + TAGS[s.kind][1];
    for (const m of marks.filter(covers).reverse()) html = `<mark data-ann="${esc(m.id)}" class="${esc(m.colour.toLowerCase())}">${html}</mark>`;
    return html;
  }).join("");
}

/** The file as HTML. Every character of it is escaped. */
export function viewHtml(view, annotations, selected) {
  return view.items.map((item) => {
    const classes = ["block", item.kind, ...(item.checked ? [] : ["unchecked"]), ...(item.index != null && item.index === selected ? ["selected"] : [])];
    const at = item.index == null ? "" : ` data-index="${item.index}"`;
    const label = item.field ? `<span class="field">${esc(item.field)}</span>` : "";
    return `<div class="${esc(classes.join(" "))}"${at}>${label}${textHtml(item, annotations)}</div>`;
  }).join("");
}

// ------------------------------------------------------------------ in the browser

const UNDONE = "provenance-undone";
const SIDE = `<header id="file-bar"><b id="file-name"></b><span class="muted">Saved to disk</span>
<button id="undo" disabled>Undo last change</button><button id="another">Open another file</button>
<p id="file-msg" role="status"></p></header><article id="file"></article>`;

/** Static text of the pane (taskpane.html) in the page's words. Done before the file is shown: its words are left alone. */
export function reword(doc, say) {
  const walker = doc.createTreeWalker(doc.body, 4 /* text nodes */);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) if (node.parentElement?.tagName !== "SCRIPT") node.nodeValue = say(node.nodeValue);
  for (const el of doc.body.querySelectorAll("[title]")) el.title = say(el.title);
}

/** Put the file beside the pane and keep it current. Returns draw(), to call when the host says something changed. */
export function startPage(doc, host, docId, api) {
  doc.body.classList.add("check");
  const side = doc.createElement("div");
  side.id = "page";
  side.innerHTML = SIDE;
  doc.body.prepend(side);
  const $ = (id) => doc.getElementById(id);
  const note = (text, error = false) => { $("file-msg").textContent = text; $("file-msg").className = text ? (error ? "error" : "info") : ""; };
  let shown = null, lost = false;

  function draw() {
    const view = host.view();
    if (!view) return;
    doc.title = `${view.name} – Provenance check`;
    $("file-name").textContent = view.name;
    $("undo").disabled = !view.can_undo;
    $("file").innerHTML = viewHtml(view, host.annotations(), host.selected());
    if (host.selected() !== shown) {
      shown = host.selected();
      $("file").querySelector(".selected")?.scrollIntoView({ block: "nearest" });
    }
  }

  $("file").addEventListener("click", (ev) => {
    if (doc.getSelection()?.toString()) return;  // the author is selecting words to copy
    const mark = ev.target.closest("mark[data-ann]"), block = ev.target.closest("[data-index]");
    if (block) shown = Number(block.dataset.index);  // already in view: do not scroll under the pointer
    if (mark) host.clickAnnotation(mark.dataset.ann);
    else if (block) host.select(Number(block.dataset.index));
  });
  doc.addEventListener("click", () => host.newGesture(), true);  // what one click writes is undone together
  $("undo").addEventListener("click", async () => {
    $("undo").disabled = true;
    try {
      await api("/md/undo", { doc: docId });
      globalThis.sessionStorage.setItem(UNDONE, "1");
      globalThis.location.reload();  // the scan was of the text before: start again from the file
    } catch (e) {
      note(e.message, true);
      $("undo").disabled = false;
    }
  });
  $("another").addEventListener("click", () => api("/md/pick", {}).catch((e) => note(e.message, true)));
  if (globalThis.sessionStorage.getItem(UNDONE)) {
    globalThis.sessionStorage.removeItem(UNDONE);
    note("Undone. Press Scan again.");
  }
  // the file may be edited elsewhere: look again every few seconds (draw() is called only when something changed)
  const look = () => host.refresh().then(() => { if (lost) { lost = false; note(""); } })
    .catch((e) => { lost = true; note(docId ? e.message : "Open a file with the Provenance check icon.", true); });
  if (docId) setInterval(look, 3000);
  look();
  return draw;
}
