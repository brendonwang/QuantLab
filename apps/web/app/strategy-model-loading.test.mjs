import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

test("strategy model loads ignore stale success, failure, and section requests", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");

  assert.match(page, /const requestId = \+\+modelRequest\.current;/);
  assert.match(page, /if \(requestId === modelRequest\.current\) setModels\(rows\);/);
  assert.match(page, /catch \{\s*if \(requestId === modelRequest\.current\) setModels\(\[\]\);/);
  assert.match(page, /return \(\) => \{ modelRequest\.current\+\+; \};/);
});
