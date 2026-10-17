import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { hasInvalidInferenceSymbols } from "./inference-symbols.mjs";
import { hasInvalidInferenceSource } from "./inference-source.mjs";

test("active models show a loading state while refresh is pending", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");

  assert.match(panel, /aria-label="Active models"><h3>Active models<\/h3>\{loading \? <p className="state">Loading active models…<\/p> : active\.length \?/);
});

test("Research / Models data tables expose explicit column headers", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const headers = [...panel.matchAll(/<th\b([^>]*)>/g)];

  assert.ok(headers.length > 0);
  assert.ok(headers.every(([, attributes]) => /\bscope="col"/.test(attributes)));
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

test("local inference source mirrors the API character, length, and credential constraints", () => {
  for (const source of ["", " source", "source\n", "source@provider", "x".repeat(65), "api token", "secret-key"]) {
    assert.equal(hasInvalidInferenceSource(source), true, source);
  }
  for (const source of ["official universe v1", "NYSE SP500—2026", "monkey-board", "keynote"]) {
    assert.equal(hasInvalidInferenceSource(source), false, source);
  }
});

test("the inference form returns on symbol errors before calling the API", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const validation = panel.indexOf("if (hasInvalidInferenceSymbols(symbols))");
  const predict = panel.indexOf("api.predictWithModel(");

  assert.notEqual(validation, -1);
  assert.ok(predict > validation);
  assert.match(panel.slice(validation, predict), /setInferenceError\([\s\S]*?\);\s*return;/);
});

test("the inference form rejects invalid eligibility sources before calling the API", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const validation = panel.indexOf("hasInvalidInferenceSource(eligibilitySource.trim())");
  const predict = panel.indexOf("api.predictWithModel(");

  assert.notEqual(validation, -1);
  assert.ok(predict > validation);
  assert.match(panel.slice(validation, predict), /setInferenceError\([\s\S]*?\);\s*return;/);
});
