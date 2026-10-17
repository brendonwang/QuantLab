import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const source = readFileSync(new URL("./settings-panel.tsx", import.meta.url), "utf8");

test("risk limit input is disabled while its save is pending", () => {
  const input = source.match(/<input id="local-paper-symbol-weight"[^>]*>/)?.[0];
  assert.ok(input, "risk limit input must exist");
  assert.match(input, /disabled=\{riskBusy\}/);
});
