import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { loadLatestPortfolioResult } from "./portfolio-result.mjs";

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

test("portfolio table scroll regions have a visible keyboard focus style", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");
  const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");
  const regions = [...source.matchAll(/<div className="table-scroll"([^>]*)>/g)];

  assert.equal(regions.length, 3);
  for (const [, attributes] of regions) {
    assert.match(attributes, /role="region"/);
    assert.match(attributes, /aria-label="[^"]+"/);
    assert.match(attributes, /tabIndex=\{0\}/);
  }
  assert.match(styles, /\.portfolio-section \.table-scroll:focus-visible\{outline:2px solid var\(--green\);outline-offset:2px\}/);
});

test("portfolio separates a stale-aware local simulated account from backtest history", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");

  for (const label of ["Local paper account", "LOCAL SIMULATED", "Selected account", "MARKED EQUITY", "CASH ALLOCATION", "Actual value (USD)", "Actual weight", "Target weight", "Actual data status", "Actual data session", "Supervised target allocation", "Target signal session", "Historical backtest portfolio"]) {
    assert.ok(source.includes(label), `missing ${label}`);
  }
  assert.match(source, /api\.listPaperAccountReferences\(\)/);
  assert.match(source, /fetchPaperAccountDetail\(accountId, api\.getPaperTradingAccount\)/);
  assert.match(source, /fetchPaperAccountTarget\(accountId, api\.getPaperAccountTarget\)/);
  assert.match(source, /setPaperTarget\(null\)/);
  assert.match(source, /requestId !== paperTargetRequestId\.current/);
  assert.match(source, /Previous supervised session snapshot/);
  assert.match(source, /No supervised target snapshot for this account yet/);
  assert.match(source, /Target snapshot is unavailable/);
  assert.match(source, /do not confirm that orders were accepted or filled/);
  assert.match(source, /Synthetic-only target · not market evidence/);
  assert.doesNotMatch(source, /paperTarget\.(?:planned_order_ids|durable_order_intent_ids)/);
  assert.match(source, /latest common stored close and may be stale/);
  assert.match(source, /not broker or live account data/);
  assert.match(source, /detailRequestId !== paperDetailRequestId\.current/);
  assert.match(source, /setPaperDetail\(null\)/);
  assert.match(source, /No local simulated accounts yet/);
  assert.match(source, /Local simulated account data is unavailable/);
  assert.match(source, /Loading local simulated account/);
  assert.match(source, /paperAllocationRows\(paperDetail\.account\.positions, paperDetail\.account\.cash_usd, paperDetail\.account\.equity_usd, paperTarget\)/);
  assert.match(source, /Use Refresh account after changes in Paper Trading to fetch a new snapshot/);
  assert.ok(source.indexOf("Target signal session ·") < source.indexOf('aria-label="Actual and target allocation table"'));
});

test("local account identifiers wrap inside the mobile metrics grid", () => {
  const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");

  assert.match(styles, /\.portfolio-current-metrics>div:first-child\{min-width:0\}/);
  assert.match(styles, /\.portfolio-current-metrics>div:first-child strong\{overflow-wrap:anywhere\}/);
});

test("portfolio marks invalid final cash percentages unavailable", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /Number\.isFinite\(final\.cash\).*Number\.isFinite\(final\.equity\)/);
  assert.match(source, /cashPercent == null \|\| !Number\.isFinite\(cashPercent\)/);
});

test("portfolio presents historical actual and target weights with diagnostics and constraints", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");

  for (const label of ["Signal-close actual allocation", "Next-session target allocation", "Expected return (5 sessions)", "Expected risk (5 sessions)", "Gross turnover", "Estimated cost", "Actual sector exposure", "Target sector exposure", "Configured constraints:"]) {
    assert.ok(source.includes(label), `missing ${label}`);
  }
  assert.match(source, /allocationRows\(event\.actual_weights, event\.weights\)/);
  assert.match(source, /allocationRows\(event\.weights, event\.actual_weights\)/);
  assert.match(source, /symbols = \[\.\.\.new Set/);
  assert.match(source, /weights\[symbol\] \?\? 0/);
  assert.match(source, /: "Cash only"/);
  assert.match(source, /Sector exposure reflects operator-supplied mappings used at each signal date/);
  assert.match(source, /These are not live holdings or current portfolio weights/);
  assert.match(source, /Latest failed backtest #/);
  assert.match(source, /api\.listBacktests\("failed"\)/);
  assert.match(source, /function grossTurnover\(/);
  assert.match(source, /grossTurnover\(event\.actual_weights, event\.weights\)/);
  assert.match(source, /if \(weights == null\) return "Unavailable"/);
  assert.match(source, /diagnostics\?\.actual_sector_exposure/);
});

test("portfolio retries a failed result request for the same completed backtest", async () => {
  const jobs = [{ id: 42, status: "completed" }];
  const loadedIds = [];
  let failedJobId = null;
  let listCalls = 0;
  let resultCalls = 0;
  const list = async () => { listCalls += 1; return jobs; };
  const getResult = async id => {
    loadedIds.push(id);
    resultCalls += 1;
    if (resultCalls === 1) throw new Error("temporary failure");
    return { run_id: "run-42" };
  };
  const onJobId = id => { failedJobId = id; };

  await assert.rejects(loadLatestPortfolioResult(list, getResult, onJobId, null));
  const result = await loadLatestPortfolioResult(list, getResult, onJobId, failedJobId);

  assert.equal(result.run_id, "run-42");
  assert.equal(listCalls, 1);
  assert.deepEqual(loadedIds, [42, 42]);
});
