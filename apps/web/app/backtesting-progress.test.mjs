import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

test("backtest progress distinguishes preparation and measurable simulation sessions", () => {
  const preparingJob = { status: "running", phase: "preparing" };
  const simulatingJob = { status: "running", phase: "simulating", completed_sessions: 3, total_sessions: 10 };
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.equal(preparingJob.phase, "preparing");
  assert.equal(`${simulatingJob.completed_sessions} of ${simulatingJob.total_sessions}`, "3 of 10");
  assert.match(source, /phase === "preparing"[\s\S]*?Preparing market data and strategy inputs/);
  assert.match(source, /phase === "simulating"[\s\S]*?Simulation session progress[\s\S]*?value=\{job\.completed_sessions\}[\s\S]*?max=\{job\.total_sessions\}/);
  assert.match(source, /Simulating \{job\.completed_sessions\} of \{job\.total_sessions/);
  assert.doesNotMatch(source, /overall percentage|overall progress/i);
});

test("completed backtests explain while persisted results are loading", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /job\.status === "completed" && !currentArtifact && artifactError\?\.jobId !== job\.id[\s\S]*?role="status" aria-live="polite">Loading saved backtest results/);
});

test("slow history requests do not overlap and invalidate every polling response", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /if \(refreshInProgress\.current\) return; refreshInProgress\.current = true;[\s\S]*?await api\.listBacktests\(\)[\s\S]*?finally \{ refreshInProgress\.current = false;/);
});

test("equity chart aligns both series to shared session dates", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /const sessions = \[\.\.\.new Set\(\[\.\.\.portfolio, \.\.\.benchmark\]\.map\(point => point\.session\)\)\]\.sort\(\);/);
  assert.match(source, /const xBySession = new Map\(sessions\.map\(\(session, index\) => \[/);
  assert.match(source, /x: xBySession\.get\(point\.session\) \?\? 350/);
});
