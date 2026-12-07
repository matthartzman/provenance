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
