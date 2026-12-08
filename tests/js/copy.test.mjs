// The author never sees developer instructions or the word "cut-off" in the pane: none of these are in its files at all.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const dir = new URL("../../src/provenance/addin/static/", import.meta.url);
const BANNED = ["uv run", "ollama pull", "sources.yaml", "(untested)", "cut-off"];

for (const name of ["taskpane.html", "taskpane.js", "logic.mjs"]) {
  test(`${name} carries no developer instructions or "cut-off"`, () => {
    const text = readFileSync(new URL(name, dir), "utf8");
    for (const b of BANNED) assert.ok(!text.includes(b), `${name} contains "${b}"`);
  });
}

test("the welcome line doesn't promise that nothing leaves this PC (rewrites may go to Claude)", () => {
  const html = readFileSync(new URL("taskpane.html", dir), "utf8");
  assert.ok(!html.includes("Nothing leaves this PC"));
});

test("the confirm before Create rewrites for all says Word can be closed, but not the service window", () => {
  const html = readFileSync(new URL("taskpane.html", dir), "utf8");
  assert.ok(html.includes("You can close Word; keep the Provenance service window open."));
});

test("clocks that tick every second are not live regions; one quiet region announces real changes", () => {
  const html = readFileSync(new URL("taskpane.html", dir), "utf8");
  const tag = (id) => html.match(new RegExp(`<[^>]*id="${id}"[^>]*>`))?.[0] || "";
  for (const id of ["rw-line", "summary"]) assert.ok(!/aria-live|role="status"/.test(tag(id)), `#${id} is a live region`);
  assert.match(tag("announce"), /aria-live="polite"/);
});
