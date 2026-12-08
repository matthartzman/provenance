import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { viewHtml } from "../../src/provenance/addin/static/md-view.mjs";
import { say, statusLine, scanSummary, scanStep, TOO_SHORT, COPY, colourFor } from "../../src/provenance/addin/static/logic.mjs";

const item = (over) => ({ kind: "paragraph", text: "Plain words.", field: "", checked: true, index: 0, spans: [], ...over });
const view = (...items) => ({ name: "a.md", items });

test("every character of the file is shown as text, never as markup", () => {
  const html = viewHtml(view(
    item({ text: `<script>alert("x")</script> & <img src=x onerror=y>` }),
    item({ kind: "other", index: null, checked: false, text: "<div onclick='z'>" }),
    item({ kind: "value", field: `a"><b>`, text: "v", index: 1 })), [], null);
  assert.ok(!/<script|<img|<div onclick|<b>/.test(html), html);
  assert.ok(html.includes("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp;"));
});

test("underlined characters are marked, and only those", () => {
  const html = viewHtml(view(item({ text: "We open at nine." })), [{ id: "a1", index: 0, start: 3, length: 4, colour: "Red" }], null);
  assert.match(html, /We <mark data-ann="a1" class="red">open<\/mark> at nine\./);
});

test("a phrase underline inside a passage underline is the one a click finds", () => {
  const html = viewHtml(view(item({ text: "one two three" })), [
    { id: "p", index: 0, start: 0, length: 13, colour: "Red" },
    { id: "w", index: 0, start: 4, length: 3, colour: "Blue" }], null);
  assert.match(html, /<mark data-ann="p" class="red"><mark data-ann="w" class="blue">two<\/mark><\/mark>/);
});

test("links and bold show as such without becoming links to follow", () => {
  const html = viewHtml(view(item({ text: "See the price list now", spans: [{ kind: "link", start: 8, end: 18 }, { kind: "bold", start: 19, end: 22 }] })), [], null);
  assert.ok(html.includes('<span class="link">price list</span> <b>now</b>') && !html.includes("<a "), html);
});

test("what is not checked is greyed, values are labelled, the selected block is shown", () => {
  const html = viewHtml(view(
    item({ kind: "value", field: "headline", index: 0 }),
    item({ kind: "heading", checked: false, index: 1 }),
    item({ kind: "other", checked: false, index: null }),
    item({ index: 2 })), [], 2);
  const blocks = html.match(/<div class="[^"]*"[^>]*>/g);
  assert.equal(blocks.length, 4);
  assert.ok(html.includes('<span class="field">headline</span>'));
  assert.ok(!blocks[0].includes("unchecked") && blocks[1].includes("unchecked") && blocks[2].includes("unchecked"));
  assert.ok(!blocks[2].includes("data-index") && blocks[3].includes('data-index="2"') && blocks[3].includes("selected"));
});

test("every underline colour the panel asks for has a style", () => {
  const css = readFileSync(new URL("../../src/provenance/addin/static/check.css", import.meta.url), "utf8");
  for (const c of [colourFor("strong"), colourFor("mild"), colourFor("weak"), "Blue"]) assert.ok(css.includes(`mark.${c.toLowerCase()}`), c);
});

const strings = () => Object.values(COPY).map((v) => (typeof v === "function" ? v(2, 1) : v));

test("in Word the wording is untouched", () => {
  for (const s of [...strings(), "Showing in Word", "Remove all underlines from the document"]) assert.equal(say(s, false), s);
  assert.equal(say("Showing in Word"), "Showing in Word");  // and Word is what is assumed
});

test("on the page nothing mentions Word", () => {
  for (const s of strings()) assert.ok(!/\bWord\b/.test(say(s, true)), say(s, true));
});

test("the page's wording", () => {
  const pairs = [
    ["Showing in Word", "Showing on the page"], ["Show it in Word", "Show it on the page"],
    ["Show the sentence in Word", "Show the sentence on the page"], ["(could not be found in Word)", "(could not be found on the page)"],
    ["Changed 2. Use Undo in Word to reverse.", "Changed 2. Use Undo last change to reverse."],
    ["put back: use Undo in Word.", "put back: use Undo last change."],
    ["You can close Word; keep the window open.", "You can close this page; keep the window open."],
    ["reopen the document and press Scan.", "open the file again and press Scan."],
    ["Remove all underlines from the document", "Remove all underlines from the file"],
    ["Scan this document to find passages", "Scan this file to find passages"],
    ["Scan the whole document again.", "Scan the whole file again."],
  ];
  for (const [word, page] of pairs) assert.equal(say(word, true), page);
});

test("the scan's progress follows the page", () => {
  globalThis.PROVENANCE_PAGE = true;
  try {
    assert.ok(!/\bWord\b|document/.test(scanStep({ phase: "marking" }, null).detail + scanStep({ phase: "reading", elapsed: 1 }, null).detail));
  } finally {
    delete globalThis.PROVENANCE_PAGE;
  }
});

test("a page too short to score says so instead of reading as clear", () => {
  assert.equal(TOO_SHORT, "Too short to check: a page needs about 150 words of text.");
  assert.equal(statusLine(0, 0, "now", true), `${TOO_SHORT} · scanned now`);
  assert.equal(statusLine(0, 0, "now"), "Nothing flagged · scanned now");
  assert.ok(scanSummary([], 3, 1, false, true).endsWith(TOO_SHORT));
  assert.ok(scanSummary([], 3, 1).endsWith("nothing flagged."));
});
