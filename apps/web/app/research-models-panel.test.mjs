import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

test("active models show a loading state while refresh is pending", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");

  assert.match(panel, /aria-label="Active models"><h3>Active models<\/h3>\{loading \? <p className="state">Loading active models…<\/p> : active\.length \?/);
});
