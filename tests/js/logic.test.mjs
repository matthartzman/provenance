import { test } from "node:test";
import assert from "node:assert/strict";
import {
  colourFor, groupCounts, joinSlices, normalise, numberLine, paraHash, replaceAllowed, rewriteLabel, toBase64, wordText,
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

test("number line: ratio, floored ratio, and old calibrations", () => {
  assert.equal(numberLine({ ratio: 12.4, ratio_floored: false, score: 0.871 }), "12× more common in AI text than in your writing · 0.87");
  assert.equal(numberLine({ ratio: 55, ratio_floored: true, score: 0.95 }), "over 55× more common in AI text than in your writing · 0.95");
  assert.equal(numberLine({ ratio: 3.25, ratio_floored: false, score: 0.5 }), "3.3× more common in AI text than in your writing · 0.50");
  assert.equal(numberLine({ ratio: null, score: 0.87 }), "0.87 · recalibrate to see how much more common in AI text");
});

test("rewrite labels say whether the flag clears", () => {
  assert.equal(rewriteLabel({ clears: true, score: 0.412 }, 0.9), "clears the flag (0.41)");
  assert.equal(rewriteLabel({ clears: false, score: 0.7 }, 0.91), "lowers the passage from 0.91 to 0.70");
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

import { MIN_PANE_WIDTH, widthToRestore } from "../../src/provenance/addin/static/logic.mjs";

test("a pane Word shrank when it was floated gets its width back; a usable width is left alone", () => {
  assert.equal(widthToRestore(120, 380), 380);           // Word squeezed it: put back what the author had
  assert.equal(widthToRestore(420, 380), null);          // wide enough: leave it
  assert.equal(widthToRestore(MIN_PANE_WIDTH, 380), null);
  assert.equal(widthToRestore(120, null), MIN_PANE_WIDTH); // nothing remembered yet: the smallest usable width
  assert.equal(widthToRestore(120, 90), MIN_PANE_WIDTH);   // never restore to something unusable
});
