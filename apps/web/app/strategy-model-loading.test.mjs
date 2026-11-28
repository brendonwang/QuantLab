import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

test("registered models refresh on Strategies entry and invalidate requests on exit", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const startupEffect = page.match(/useEffect\(\(\) => \{\s*api\.health\(\)[\s\S]*?\n  \}, \[loadModels, loadStrategies\]\);/)?.[0];
  const sectionEffect = page.match(/useEffect\(\(\) => \{\s*if \(activeSection !== "strategies"\) return;[\s\S]*?\n  \}, \[activeSection, loadModels\]\);/)?.[0];

  assert.ok(startupEffect);
  assert.ok(sectionEffect);
  assert.match(startupEffect, /if \(location\.hash !== "#strategies"\) void loadModels\(\);/);
  assert.match(sectionEffect, /if \(activeSection !== "strategies"\) return;[\s\S]*?void loadModels\(\);/);
  assert.match(sectionEffect, /return \(\) => \{ modelRequest\.current\+\+; \};/);
});

test("strategy model loads ignore stale success, failure, and unmounted requests", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");

  assert.match(page, /const requestId = \+\+modelRequest\.current;/);
  assert.match(page, /if \(requestId === modelRequest\.current\) setModels\(rows\);/);
  assert.match(page, /catch \{\s*if \(requestId === modelRequest\.current\) \{\s*setModelsError\("Could not load registered models\."\);/);
  assert.doesNotMatch(page, /setModels\(\[\]\);/);
  assert.match(page, /return \(\) => \{ modelRequest\.current\+\+; \};/);
  assert.match(page, /disabled=\{saving \|\| actionBusy \|\| eligibilityImporting \|\| models === null\}/);
  assert.match(page, /modelsError && <div className="form-error" role="alert">\{modelsError\} <button type="button" className="market-button secondary" onClick=\{\(\) => void loadModels\(\)\}>Retry model list<\/button><\/div>/);
});
