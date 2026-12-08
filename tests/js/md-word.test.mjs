import { test } from "node:test";
import assert from "node:assert/strict";
import { createHost, oneAtATime } from "../../src/provenance/addin/static/md-word.mjs";
import { paraHash, joinSlices } from "../../src/provenance/addin/static/logic.mjs";

const PARAS = ["Opening hours", "We open at nine. We close at five.", "Ask at the desk for the key."];

function fake(paragraphs = PARAS) {
  const file = { paragraphs: [...paragraphs], version: 1, writes: [], reads: 0, refuse: null };
  const view = () => ({ name: "hours.md", path: "C:\\site\\hours.md", version: String(file.version), doc: "d", can_undo: file.writes.length > 0,
    paragraphs: [...file.paragraphs],
    items: file.paragraphs.map((text, index) => ({ kind: "paragraph", text, field: "", checked: true, index, spans: [] })) });
  const api = async (path, body) => {
    if (path.startsWith("/md/read")) { file.reads++; return view(); }
    assert.equal(path, "/md/write");
    if (file.refuse) throw new Error(file.refuse);
    if (file.paragraphs[body.index] !== body.expect) throw new Error("This paragraph changed since the scan; Rescan.");
    file.writes.push(body);
    file.paragraphs[body.index] = body.text;
    file.version++;
    return view();
  };
  return { file, api };
}

async function host(paragraphs) {
  const { file, api } = fake(paragraphs);
  const changes = [];
  const h = createHost({ docId: "d", api, onChange: () => changes.push(1) });
  await h.refresh();
  return { h, file, changes };
}

const paragraphs = async (ctx) => {
  const ps = ctx.document.body.paragraphs;
  ps.load("items/text");
  await ctx.sync();
  return ps.items;
};

test("the panel reads the page's paragraphs, with the same hashes", async () => {
  const { h } = await host();
  const texts = await h.Word.run(async (ctx) => (await paragraphs(ctx)).map((p) => p.text));
  assert.deepEqual(texts, PARAS);
  assert.equal(await paraHash(texts[1]), await paraHash(PARAS[1]));
});

test("Office says where the file is and hands over no document bytes", async () => {
  const { h } = await host();
  const { Office } = h;
  assert.equal(Office.context.document.url, "C:\\site\\hours.md");
  assert.equal(Office.context.requirements.isSetSupported("WordApi", "1.7"), true);
  const slices = await new Promise((resolve) => {
    Office.context.document.getFileAsync(Office.FileType.Compressed, {}, (r) => {
      assert.equal(r.status, Office.AsyncResultStatus.Succeeded);
      assert.equal(r.value.sliceCount, 0);
      r.value.closeAsync();
      resolve(joinSlices([]));
    });
  });
  assert.equal(slices.length, 0);
});

test("onReady waits for the file, so the panel knows its path", async () => {
  const { api } = fake();
  const h = createHost({ docId: "d", api, onChange: () => {} });
  const url = await new Promise((resolve) => h.Office.onReady(() => resolve(h.Office.context.document.url)));
  assert.equal(url, "C:\\site\\hours.md");
});

test("replacing a paragraph writes it with what it held", async () => {
  const { h, file } = await host();
  await h.Word.run(async (ctx) => {
    const p = (await paragraphs(ctx))[2];
    p.insertText("The key is at the desk.", "Replace");
    assert.equal(file.writes.length, 0);  // nothing changes until sync
    await ctx.sync();
    assert.equal(p.text, "The key is at the desk.");
  });
  const [w] = file.writes;
  assert.deepEqual([w.doc, w.index, w.expect, w.text], ["d", 2, PARAS[2], "The key is at the desk."]);
  assert.ok(w.group);
});

test("replacing found words writes the paragraph with only those changed", async () => {
  const { h, file } = await host();
  await h.Word.run(async (ctx) => {
    const p = (await paragraphs(ctx))[1];
    const found = p.search("we ", { matchCase: false });
    found.load("items");
    await ctx.sync();
    assert.equal(found.items.length, 2);
    const put = found.items[1].insertText("They ", "Replace");
    put.select();
    await ctx.sync();
    assert.equal(put.text, "They ");
  });
  assert.equal(file.writes[0].text, "We open at nine. They close at five.");
  assert.equal(h.selected(), 1);
});

test("a long stretch is found by its two ends", async () => {
  const { h, file } = await host();
  await h.Word.run(async (ctx) => {
    const p = (await paragraphs(ctx))[1];
    const [head, tail] = [p.search("open"), p.search("five")];
    await ctx.sync();
    head.items[0].expandTo(tail.items[0]).insertText("shut", "Replace");
  });
  assert.equal(file.writes[0].text, "We shut.");  // run syncs what is still waiting, as Word does
});

test("a refused write says why and leaves the paragraph", async () => {
  const { h, file } = await host();
  file.refuse = "This rewrite changes words that carry a link or formatting.";
  await assert.rejects(h.Word.run(async (ctx) => {
    const p = (await paragraphs(ctx))[1];
    p.insertText("New.", "Replace");
    try { await ctx.sync(); } finally { assert.equal(p.text, PARAS[1]); }
  }), /link or formatting/);
});

test("Word's checks before a replace find nothing in the way", async () => {
  const { h } = await host();
  await h.Word.run(async (ctx) => {
    const p = (await paragraphs(ctx))[1];
    for (const c of [p.footnotes, p.endnotes, p.fields, p.contentControls, p.getTrackedChanges(), p.getRange().getComments(), p.getRange().getHyperlinkRanges()]) {
      c.load("items");
      await ctx.sync();
      assert.equal(c.items.length, 0);
    }
  });
});

const underline = (h, index, start, length, colorScheme = "Red") => h.Word.run(async (ctx) => {
  const result = (await paragraphs(ctx))[index].insertAnnotations({ critiques: [{ start, length, colorScheme }] });
  await ctx.sync();
  return result.value;
});

test("underlines are listed, clicked and removed", async () => {
  const { h } = await host();
  const [id] = await underline(h, 1, 0, 7);
  assert.deepEqual(h.annotations(), [{ id, index: 1, start: 0, length: 7, colour: "Red" }]);
  const clicked = [];
  await h.Word.run(async (ctx) => { ctx.document.onAnnotationClicked.add((a) => clicked.push(a.id)); await ctx.sync(); });
  await h.clickAnnotation(id);
  assert.deepEqual(clicked, [id]);
  assert.equal(h.selected(), 1);  // the paragraph clicked in is the one shown as selected
  await h.Word.run(async (ctx) => {
    const r = ctx.document.getAnnotationById(id).critiqueAnnotation.range;
    r.load("text");
    await ctx.sync();
    assert.equal(r.text, "We open");
    ctx.document.getAnnotationById(id).delete();
    await ctx.sync();
  });
  assert.deepEqual(h.annotations(), []);
});

test("underlines move with the words around them when one word is swapped", async () => {
  const { h } = await host();
  const [whole] = await underline(h, 1, 0, PARAS[1].length);
  const [before] = await underline(h, 1, 0, 2, "Blue");
  const [after] = await underline(h, 1, PARAS[1].indexOf("five"), 4, "Blue");
  await h.Word.run(async (ctx) => {
    const found = (await paragraphs(ctx))[1].search("close");
    await ctx.sync();
    found.items[0].insertText("finish up", "Replace");
    await ctx.sync();
  });
  const now = Object.fromEntries(h.annotations().map((a) => [a.id, [a.start, a.length]]));
  const text = "We open at nine. We finish up at five.";
  assert.deepEqual(now[whole], [0, text.length]);
  assert.deepEqual(now[before], [0, 2]);
  assert.deepEqual(now[after], [text.indexOf("five"), 4]);
});

test("rewriting a whole paragraph takes its underlines off", async () => {
  const { h } = await host();
  await underline(h, 1, 0, 7);
  const [kept] = await underline(h, 2, 0, 3);
  await h.Word.run(async (ctx) => { (await paragraphs(ctx))[1].insertText("New.", "Replace"); await ctx.sync(); });
  assert.deepEqual(h.annotations().map((a) => a.id), [kept]);
});

test("after an edit elsewhere, underlines follow their paragraph or go", async () => {
  const { h, file } = await host();
  await underline(h, 1, 0, 7);
  const [moved] = await underline(h, 2, 0, 3);
  file.paragraphs = ["New first line.", "Opening hours", "We open at ten.", PARAS[2]];
  file.version++;
  await h.refresh();
  assert.deepEqual(h.annotations().map((a) => [a.id, a.index]), [[moved, 3]]);
});

test("clicking a paragraph tells the panel which one", async () => {
  const { h } = await host();
  const seen = [];
  h.Office.context.document.addHandlerAsync(h.Office.EventType.DocumentSelectionChanged, async () => {
    seen.push(await h.Word.run(async (ctx) => {
      const p = ctx.document.getSelection().paragraphs.getFirst();
      p.load("text");
      await ctx.sync();
      return p.text;
    }));
  });
  await h.select(2);
  assert.deepEqual(seen, [PARAS[2]]);
});

test("writes of one click share a group, the next click has its own", async () => {
  const { h, file } = await host();
  const write = (i, text) => h.Word.run(async (ctx) => { (await paragraphs(ctx))[i].insertText(text, "Replace"); await ctx.sync(); });
  h.newGesture();
  await write(1, "One.");
  await write(2, "Two.");
  h.newGesture();
  await write(1, "Three.");
  const [a, b, c] = file.writes.map((w) => w.group);
  assert.equal(a, b);
  assert.notEqual(b, c);
});

test("the page is told when something to draw changed", async () => {
  const { h, file, changes } = await host();
  const at = () => changes.length;
  let n = at();
  await h.refresh();
  assert.equal(at(), n);  // the same file again: nothing to redraw
  file.version++;
  await h.refresh();
  assert.equal(at(), ++n);
  await underline(h, 1, 0, 2);
  assert.ok(at() > n);
});

test("a slow look at the file never undoes what a write just showed", async () => {
  const { file, api } = fake();
  let release;
  let hold = false;
  const slow = async (path, body) => {
    const answer = await api(path, body);  // what the service saw when it was asked
    if (hold && path.startsWith("/md/read")) { hold = false; await new Promise((r) => { release = r; }); }
    return answer;
  };
  const h = createHost({ docId: "d", api: slow, onChange: () => {} });
  await h.refresh();
  hold = true;
  const poll = h.refresh();
  await new Promise((r) => setImmediate(r));
  await h.Word.run(async (ctx) => { (await paragraphs(ctx))[2].insertText("New words.", "Replace"); await ctx.sync(); });
  release();
  await poll;
  assert.equal(h.view().paragraphs[2], "New words.");
  assert.equal(file.writes.length, 1);
});

test("a question still waiting is not asked a second time", async () => {
  const asked = [], waiting = [];
  const fetch = (url, options) => new Promise((resolve) => { asked.push([url, options?.method || "GET"]); waiting.push(resolve); });
  const once = oneAtATime(fetch);
  const a = once("/api/suggestion-states?scan_id=1"), b = once("/api/suggestion-states?scan_id=1");
  once("/api/suggestion-states?scan_id=2");
  once("/api/replace", { method: "POST" });
  once("/api/replace", { method: "POST" });
  assert.deepEqual(asked.map(([u]) => u), ["/api/suggestion-states?scan_id=1", "/api/suggestion-states?scan_id=2", "/api/replace", "/api/replace"]);
  const answer = { copies: 0, clone() { this.copies++; return { n: this.copies }; } };
  waiting[0](answer);
  assert.deepEqual([(await a).n, (await b).n].sort(), [1, 2]);  // each caller reads its own copy
  once("/api/suggestion-states?scan_id=1");
  assert.equal(asked.length, 5);  // answered: the next question is asked again
});

test("after a change, a question asked before it is not reused", async () => {
  const asked = [], answers = [];
  const fetch = (url, options) => new Promise((resolve) => { asked.push(`${options?.method || "GET"} ${url}`); answers.push(resolve); });
  const once = oneAtATime(fetch);
  once("/api/md/read?doc=d");
  const write = once("/api/md/write", { method: "POST" });
  once("/api/md/read?doc=d");  // sent while the change is on its way
  answers[1]({ clone: () => ({}) });
  await write;
  once("/api/md/read?doc=d");  // and after it answered: the earlier looks may show the file as it was
  assert.deepEqual(asked, ["GET /api/md/read?doc=d", "POST /api/md/write", "GET /api/md/read?doc=d", "GET /api/md/read?doc=d"]);
});
