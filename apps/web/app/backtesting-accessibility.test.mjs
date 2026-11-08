import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

test("backtest comparison and fill-history tables have captions and column headers", () => {
  const tables = [...source.matchAll(/<div className="table-scroll"[^>]*><table>(.*?)<\/table><\/div>/gs)].map(([, table]) => table);
  const comparison = tables.find(table => table.includes("Performance metrics and settings for the selected completed backtest runs"));
  const fills = tables.find(table => table.includes("Executed and partially executed orders recorded for this backtest"));

  assert.ok(comparison, "comparison table must have an identifying caption");
  assert.ok(fills, "fill-history table must have an identifying caption");
  for (const table of [comparison, fills]) {
    const headers = [...table.matchAll(/<th\b([^>]*)>/g)];
    assert.ok(headers.length > 0);
    assert.ok(headers.every(([, attributes]) => /\bscope="col"/.test(attributes)));
  }
});
