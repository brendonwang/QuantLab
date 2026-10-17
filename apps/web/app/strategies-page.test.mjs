import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

test("strategy list loading and empty states are announced to assistive technology", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const list = page.match(/<section className="list-panel" aria-label="Strategies list">([\s\S]*?)<\/section>/)?.[1];

  assert.ok(list);
  assert.match(list, /<div className="state" role="status" aria-live="polite">Loading strategies/);
  assert.match(list, /!strategiesLoaded && error \? <div className="state" role="status" aria-live="polite">Strategies could not be loaded/);
  assert.match(list, /<div className="state empty" role="status" aria-live="polite">/);
});

test("decorative strategy glyphs are hidden from assistive technology", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const list = page.match(/<section className="list-panel" aria-label="Strategies list">([\s\S]*?)<\/section>/)?.[1];

  assert.ok(list);
  assert.match(list, /<div className="empty-icon" aria-hidden="true">⌁<\/div>/);
  assert.match(list, /<div className="strategy-icon" aria-hidden="true">⌁<\/div>/);
});

test("canceling strategy archive returns before the archive API call", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const archive = page.match(/async function archiveStrategy\(strategy: Strategy\) \{([\s\S]*?)\n  \}/)?.[1];

  assert.ok(archive);
  assert.match(archive, /actionBusy \|\| !window\.confirm\(`Archive "\$\{strategy\.name\}"\?/);
  assert.ok(archive.indexOf("window.confirm") < archive.indexOf("api.archiveStrategy(strategy.id)"));
});
