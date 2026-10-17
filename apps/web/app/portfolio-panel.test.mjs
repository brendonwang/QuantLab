import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

test("portfolio loading state is announced to assistive technology", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /loading \? <div className="state" role="status" aria-live="polite">Loading persisted backtest/);
});

test("portfolio empty state is announced to assistive technology", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /<div className="state empty" role="status" aria-live="polite">No completed backtest results yet/);
});

test("portfolio displays the loaded artifact run identifier", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /<span>BACKTEST RUN<\/span>/);
  assert.match(source, /\{artifact\.run_id\}/);
});
