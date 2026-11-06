import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const source = readFileSync(new URL("./settings-panel.tsx", import.meta.url), "utf8");

test("risk limit input is disabled while its save is pending", () => {
  const input = source.match(/<input id="local-paper-symbol-weight"[^>]*>/)?.[0];
  assert.ok(input, "risk limit input must exist");
  assert.match(input, /disabled=\{riskBusy \|\| maxSymbolWeight === null\}/);
});

test("settings diagnostics loading state is announced to assistive technology", () => {
  assert.match(source, /<div className="settings-state" role="status" aria-live="polite">Loading local diagnostics/);
});

test("storage table has an accessible caption and column headers", () => {
  const table = source.match(/<div className="table-scroll"><table>(.*?)<\/table><\/div>/s)?.[1];
  assert.ok(table, "storage table must exist");
  assert.match(table, /<caption>Managed storage locations and usage<\/caption>/);
  assert.equal((table.match(/<th scope="col">/g) ?? []).length, 4);
});

test("missing paper risk settings leave diagnostics visible and risk editing disabled", () => {
  assert.match(source, /maxSymbolWeight === null \? "Unavailable"/);
  assert.match(source, /Paper trading remains blocked until this risk limit is restored\./);
  assert.match(source, /disabled=\{riskBusy \|\| maxSymbolWeight === null \|\| credentialBusy/);
});

test("settings shows background worker health and explains degraded service state", () => {
  assert.match(source, /<dt>BACKTEST WORKER THREAD<\/dt><dd>\{diagnostics\.workers\.backtest\}<\/dd>/);
  assert.match(source, /<dt>SUPERVISED PAPER WORKER THREAD<\/dt><dd>\{diagnostics\.workers\.supervised_paper_sessions\}<\/dd>/);
  assert.match(source, /diagnostics\.status === "degraded"/);
  assert.match(source, /A background worker thread is unavailable\./);
  assert.match(source, /Worker status reports thread liveness only/);
});

test("Alpaca settings describe local raw, adjusted, and action snapshots without claims", () => {
  const alpaca = source.match(/<h3>Alpaca historical data<\/h3>(.*?)<\/section>/s)?.[1];
  assert.ok(alpaca, "Alpaca historical data section must exist");
  assert.match(alpaca, /stores raw and all-adjusted bars plus a corporate-action snapshot locally/);
  assert.match(alpaca, /Provider rights and action completeness remain unverified/);
  assert.match(alpaca, /does not upload market data to Colab/);
  assert.doesNotMatch(alpaca, /does not import corporate actions, adjusted history/);
});
