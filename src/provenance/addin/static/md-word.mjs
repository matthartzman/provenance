// The check page's stand-in for Office.js: the same task pane runs in a browser over a Markdown file instead of a Word
// document. It offers only what taskpane.js calls. Paragraphs come from the service (/md/read), a change is written to
// the file (/md/write) on ctx.sync(), and underlines are kept here for the page to draw.

import { say } from "./logic.mjs";
import { reword, startPage } from "./md-view.mjs";

/** createHost({docId, api, onChange}): api(path, body?) resolves to the service's JSON or throws with its words. */
export function createHost({ docId, api, onChange }) {
  let view = null, selected = null, group = 1, lastId = 0, writes = 0, dirty = false;
  const annotations = new Map();  // id -> {id, index, start, length, colour, text}
  const onSelection = [], onClick = [];

  const texts = () => view?.paragraphs || [];

  /** Where the paragraph reading ``text`` is now, nearest to where it was; -1 once it is gone. */
  const nearest = (text, was) => texts().reduce((best, t, i) => (t === text && (best < 0 || Math.abs(i - was) < Math.abs(best - was)) ? i : best), -1);

  function take(next) {
    if (view && view.version === next.version) { view = next; return; }
    const held = selected == null ? null : texts()[selected];
    view = next;
    for (const a of annotations.values()) {
      const i = texts()[a.index] === a.text ? a.index : nearest(a.text, a.index);
      if (i < 0) annotations.delete(a.id); else a.index = i;
    }
    if (held != null) { const i = nearest(held, selected); selected = i < 0 ? null : i; }
    dirty = true;
  }

  const flushChange = () => { if (dirty) { dirty = false; onChange(); } };

  async function refresh() {
    const before = writes;
    const next = await api(`/md/read?doc=${encodeURIComponent(docId)}`);
    if (before === writes) take(next);  // a write answered meanwhile: this look is older than what is shown
    flushChange();
    return view;
  }

  /** Underlines in a changed paragraph move with the words as Word's do; a whole new paragraph loses them. */
  function moveMarks(index, edit, now) {
    for (const a of [...annotations.values()].filter((x) => x.index === index)) {
      const end = a.start + a.length;
      if (!edit) annotations.delete(a.id);
      else if (end <= edit.start) a.text = now;
      else if (a.start >= edit.end) { a.start += edit.delta; a.text = now; }
      else if (a.start <= edit.start && edit.end <= end) { a.length += edit.delta; a.text = now; }
      else annotations.delete(a.id);
    }
  }

  async function write(index, expect, text, edit) {
    const next = await api("/md/write", { doc: docId, index, expect, text, group: `${group}` });
    writes++;
    moveMarks(index, edit, next.paragraphs[index]);
    take(next);
    dirty = true;
  }

  const collection = (items) => ({ load() {}, get items() { return items(); } });
  const nothing = () => collection(() => []);

  function context() {
    const ops = [];
    const later = (fn) => ops.push(fn);
    const choose = (index) => later(() => { selected = index; dirty = true; });

    const range = (index, start, end) => ({
      index, start, end,
      get text() { return texts()[index].slice(start, end); },
      load() {},
      select() { choose(index); },
      insertText(put) {
        const was = texts()[index];
        const changed = range(index, start, start + put.length);
        later(() => write(index, was, was.slice(0, start) + put + was.slice(end), { start, end, delta: put.length - (end - start) }));
        return changed;
      },
      expandTo(other) { return range(index, Math.min(start, other.start), Math.max(end, other.end)); },
      getComments: nothing,
      getHyperlinkRanges: nothing,
    });

    const paragraph = (index) => ({
      get text() { return texts()[index] ?? ""; },
      load() {},
      select() { choose(index); },
      insertText(put) {
        const was = texts()[index];
        later(() => write(index, was, put, null));
      },
      insertAnnotations({ critiques }) {
        const result = { value: [] };
        later(() => {
          for (const c of critiques) {
            const id = `a${++lastId}`;
            annotations.set(id, { id, index, start: c.start, length: c.length, colour: c.colorScheme, text: texts()[index] });
            result.value.push(id);
          }
          dirty = true;
        });
        return result;
      },
      search(sub) {
        return collection(() => {
          const hay = texts()[index].toLowerCase(), needle = sub.toLowerCase(), found = [];
          for (let at = hay.indexOf(needle); needle && at >= 0; at = hay.indexOf(needle, at + needle.length)) found.push(range(index, at, at + needle.length));
          return found;
        });
      },
      getRange() { return range(index, 0, texts()[index].length); },
      getTrackedChanges: nothing,
      footnotes: nothing(),
      endnotes: nothing(),
      fields: nothing(),
      contentControls: nothing(),
    });

    let all = null;
    const ctx = {
      async sync() {
        try {
          while (ops.length) await ops.shift()();
        } catch (e) {
          ops.length = 0;
          throw e;
        } finally {
          flushChange();
        }
      },
      document: {
        body: { paragraphs: collection(() => (all ||= texts().map((_, i) => paragraph(i)))) },
        getSelection: () => ({ paragraphs: { getFirst: () => paragraph(selected ?? -1) } }),
        getAnnotationById: (id) => ({
          delete() { later(() => { if (annotations.delete(id)) dirty = true; }); },
          get critiqueAnnotation() {
            const a = annotations.get(id);
            if (!a) throw new Error("That underline is gone.");
            return { range: range(a.index, a.start, a.start + a.length) };
          },
        }),
        onAnnotationClicked: { add: (fn) => onClick.push(fn) },
      },
    };
    return ctx;
  }

  const Word = {
    async run(fn) {
      await refresh();
      const ctx = context();
      const out = await fn(ctx);
      await ctx.sync();
      return out;
    },
  };

  const Office = {
    FileType: { Compressed: "compressed" },
    AsyncResultStatus: { Succeeded: "succeeded", Failed: "failed" },
    EventType: { DocumentSelectionChanged: "selection" },
    onReady(fn) { return refresh().then(fn); },
    context: {
      requirements: { isSetSupported: () => true },
      document: {
        get url() { return view?.path || ""; },
        // the service reads the file itself for a scan, so no document is sent
        getFileAsync(type, options, done) {
          done({ status: "succeeded", value: { sliceCount: 0, closeAsync() {}, getSliceAsync() {} } });
        },
        addHandlerAsync(type, fn) { onSelection.push(fn); },
      },
    },
  };

  return {
    Office,
    Word,
    refresh,
    view: () => view,
    annotations: () => [...annotations.values()].map(({ id, index, start, length, colour }) => ({ id, index, start, length, colour })),
    selected: () => selected,
    /** The author clicked a paragraph on the page. */
    async select(index) {
      selected = index;
      onChange();
      for (const fn of onSelection) await fn();
    },
    /** The author clicked an underline on the page. */
    async clickAnnotation(id) {
      const a = annotations.get(id);
      if (a) { selected = a.index; onChange(); }
      for (const fn of onClick) await fn({ id });
    },
    /** A new click in the pane: what it writes is undone together. */
    newGesture() { group++; },
  };
}

/** A browser sends only a few requests at a time to one address. The panel asks some questions every few seconds, and on
 * a busy PC an answer can take a minute: asking again before it comes would leave no room for Replace or Undo. */
export function oneAtATime(fetch) {
  const waiting = new Map();
  let changes = 0;  // an answer to a question asked before a change is not shared with one asked after it
  return (url, options) => {
    if (options?.method && options.method !== "GET") {
      changes++;
      return fetch(url, options).finally(() => changes++);
    }
    const key = `${changes} ${url}`;
    if (!waiting.has(key)) waiting.set(key, fetch(url, options).finally(() => waiting.delete(key)));
    return waiting.get(key).then((answer) => answer.clone());
  };
}

// ------------------------------------------------------------------ in the browser

export async function serviceApi(path, body) {
  const res = await fetch("/api" + path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `The service answered ${res.status}.`);
  return data;
}

// taskpane.js runs right after this module, so the globals are set without waiting for anything
if (globalThis.document) {
  const docId = new URLSearchParams(globalThis.location.search).get("doc") || "";
  let draw = () => {};
  const host = createHost({ docId, api: serviceApi, onChange: () => draw() });
  globalThis.PROVENANCE_PAGE = true;
  globalThis.fetch = oneAtATime(globalThis.fetch.bind(globalThis));
  globalThis.Office = host.Office;
  globalThis.Word = host.Word;
  reword(globalThis.document, say);
  draw = startPage(globalThis.document, host, docId, serviceApi);
}
