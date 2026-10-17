import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { hasInvalidInferenceSymbols } from "./inference-symbols.mjs";

test("active models show a loading state while refresh is pending", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");

  assert.match(panel, /aria-label="Active models"><h3>Active models<\/h3>\{loading \? <p className="state">Loading active models…<\/p> : active\.length \?/);
});

test("local inference rejects case-insensitive duplicate symbols before requesting a forecast", () => {
  assert.equal(hasInvalidInferenceSymbols(["SPY", "spy"]), true);
});

test("local inference rejects invalid ticker characters before requesting a forecast", () => {
  assert.equal(hasInvalidInferenceSymbols(["SPY", "BRK/ B"]), true);
});

test("local inference allows a unique valid ticker list through to the API", () => {
  assert.equal(hasInvalidInferenceSymbols(["SPY", "BRK.B", "BRK-B"]), false);
});

test("the inference form returns on symbol errors before calling the API", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const validation = panel.indexOf("if (hasInvalidInferenceSymbols(symbols))");
  const predict = panel.indexOf("api.predictWithModel(");

  assert.notEqual(validation, -1);
  assert.ok(predict > validation);
  assert.match(panel.slice(validation, predict), /setInferenceError\([\s\S]*?\);\s*return;/);
});
