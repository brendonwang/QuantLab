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
