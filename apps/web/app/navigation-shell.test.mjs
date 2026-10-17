import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

test("sidebar navigation remains reachable when its contents exceed viewport height", () => {
  const css = readFileSync(new URL("./globals.css", import.meta.url), "utf8");

  assert.match(css, /\.sidebar\s*\{[^}]*overflow-y:\s*auto/);
});
