import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

test("backtest comparison and order-outcomes tables have captions and column headers", () => {
  const tables = [...source.matchAll(/<div className="table-scroll"[^>]*><table>(.*?)<\/table><\/div>/gs)].map(([, table]) => table);
  const comparison = tables.find(table => table.includes("Performance metrics and settings for the selected completed backtest runs"));
  const fills = tables.find(table => table.includes("Executed, partially executed, and unfilled orders recorded for this backtest"));

  assert.ok(comparison, "comparison table must have an identifying caption");
  assert.ok(fills, "fill-history table must have an identifying caption");
  assert.match(source, /className="table-scroll" role="region" aria-label="Backtest order outcomes" tabIndex=\{0\}/);
  for (const table of [comparison, fills]) {
    const headers = [...table.matchAll(/<th\b([^>]*)>/g)];
    assert.ok(headers.length > 0);
    assert.ok(headers.every(([, attributes]) => /\bscope="col"/.test(attributes)));
  }
});

test("comparison settings JSON wraps within the Backtesting content column", () => {
  const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");

  assert.match(source, /<td><details><summary>View settings<\/summary><code>\{JSON\.stringify/);
  assert.match(styles, /\.backtesting-section \.bt-results td code\{[^}]*display:block;[^}]*max-width:100%;[^}]*white-space:pre-wrap;[^}]*overflow-wrap:anywhere\}/);
});

test("equity and drawdown charts support keyboard session navigation", () => {
  const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");
  const drawdown = source.slice(source.indexOf("function LineChart"), source.indexOf("export function EquityChart"));
  const equity = source.slice(source.indexOf("export function EquityChart"), source.indexOf("const metricNames"));

  assert.equal((source.match(/tabIndex=\{0\} aria-keyshortcuts="ArrowLeft ArrowRight Home End"/g) ?? []).length, 2);
  assert.equal((source.match(/onKeyDown=\{event => \{ const next = nextChartSessionIndex\(event\.key, keyboardIndex \?\? hoverIndex, (?:samples|sessions)\.length/g) ?? []).length, 2);
  assert.match(source, /function nextChartSessionIndex[\s\S]*?key === "Home"\) return 0[\s\S]*?key === "End"\) return count - 1[\s\S]*?key !== "ArrowLeft" && key !== "ArrowRight"/);
  assert.equal((source.match(/onBlur=\{\(\) => \{ setHoverIndex\(null\); setKeyboardIndex\(null\); \}\}/g) ?? []).length, 2);
  assert.match(styles, /\.backtesting-section \.backtest-chart:focus-visible\{outline:2px solid var\(--green\);outline-offset:2px\}/);
  assert.match(styles, /\.dashboard-panel \.table-scroll:focus-visible,\.dashboard-panel \.backtest-chart:focus-visible\{outline:2px solid var\(--green\);outline-offset:2px\}/);
  for (const chart of [drawdown, equity]) {
    assert.match(chart, /role="status" aria-live="polite" aria-atomic="true">\{keyboardIndex === null \? "" : `\$\{/);
    assert.match(chart, /onKeyDown=\{event => \{[\s\S]*?setKeyboardIndex\(next\)/);
    assert.match(chart, /onPointerMove=\{event => \{ setKeyboardIndex\(null\);/);
    assert.match(chart, /onBlur=\{\(\) => \{ setHoverIndex\(null\); setKeyboardIndex\(null\); \}\}/);
  }
  assert.match(drawdown, /\$\{samples\[keyboardIndex\]\.session\}\. Drawdown \$\{\(samples\[keyboardIndex\]\.value \* 100\)\.toFixed\(2\)\} percent/);
  assert.match(equity, /\$\{sessions\[keyboardIndex\]\}\. Portfolio equity[\s\S]*?\. SPY benchmark equity/);
  assert.match(styles, /\.backtesting-section \.bt-chart-announcement\{position:absolute;width:1px;height:1px/);
});
