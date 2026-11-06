import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

test("strategy model loads ignore stale success, failure, and section requests", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");

  assert.match(page, /const requestId = \+\+modelRequest\.current;/);
  assert.match(page, /if \(requestId === modelRequest\.current\) setModels\(rows\);/);
  assert.match(page, /catch \{\s*if \(requestId === modelRequest\.current\) \{\s*setModelsError\("Could not load registered models\."\);/);
  assert.doesNotMatch(page, /setModels\(\[\]\);/);
  assert.match(page, /return \(\) => \{ modelRequest\.current\+\+; \};/);
  assert.match(page, /disabled=\{saving \|\| models === null\}/);
  assert.match(page, /modelsError && <div className="form-error" role="alert">\{modelsError\} <button type="button" className="market-button secondary" onClick=\{\(\) => void loadModels\(\)\}>Retry model list<\/button><\/div>/);
});
