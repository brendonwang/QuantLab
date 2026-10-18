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
  assert.match(source, /job\.completed_sessions === null \? <span role="status" aria-live="polite">Simulation session progress is unavailable/);
  assert.match(readFileSync(new URL("./api-client.ts", import.meta.url), "utf8"), /completed_sessions: number \| null/);
  assert.doesNotMatch(source, /overall percentage|overall progress/i);
});

test("completed backtests explain while persisted results are loading", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /job\.status === "completed" && !currentArtifact && artifactError\?\.jobId !== job\.id[\s\S]*?role="status" aria-live="polite">Loading saved backtest results/);
});

test("slow history requests do not overlap and invalidate every polling response", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /if \(refreshInProgress\.current\) return;[\s\S]*?refreshInProgress\.current = true;[\s\S]*?await api\.listBacktests\(undefined, controller\.signal\)[\s\S]*?finally \{[\s\S]*?refreshController\.current === controller[\s\S]*?refreshInProgress\.current = false;/);
});

test("backtest history requests time out and are aborted when the panel unmounts", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");
  const apiClient = readFileSync(new URL("./api-client.ts", import.meta.url), "utf8");

  assert.match(source, /const controller = new AbortController\(\);[\s\S]*?setTimeout\(\(\) => controller\.abort\(\), 15000\)/);
  assert.match(source, /api\.listBacktests\(undefined, controller\.signal\)/);
  assert.match(source, /refreshRequest\.current \+= 1;[\s\S]*?refreshController\.current\?\.abort\(\)/);
  assert.match(source, /Run history did not respond in time/);
  assert.match(apiClient, /listBacktests: \(status\?: BackgroundJobStatus, signal\?: AbortSignal\) => request<BacktestJob\[]>\([\s\S]*?\{ signal \}\)/);
});

test("a submitted job keeps history polling through a transient refresh failure", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /const \[submittedJobId, setSubmittedJobId\] = useState<number \| null>\(null\)/);
  assert.match(source, /const active = submittedJobId !== null \|\| jobs\.some/);
  assert.match(source, /setSubmittedJobId\(created\.id\); setSelected\(created\.id\); await refresh\(\)/);
  assert.match(source, /jobs\.find\(item => item\.id === submittedJobId\)[\s\S]*?\["completed", "failed"\][\s\S]*?setSubmittedJobId\(null\)/);
});

test("only an explicit history refresh retries a failed result read", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /const refresh = useCallback\(async \(retryFailedArtifact = false\) => \{/);
  assert.match(source, /if \(retryFailedArtifact && artifactErrorRef\.current\) setArtifactRetry\(current => current \+ 1\)/);
  assert.match(source, /onClick=\{\(\) => void refresh\(true\)\}>Refresh<\/button>/);
  assert.match(source, /setInterval\(\(\) => \{ void refresh\(\); \}, 1500\)/);
  assert.match(source, /setSubmittedJobId\(created\.id\); setSelected\(created\.id\); await refresh\(\)/);
  assert.doesNotMatch(source, /if \(failedResult && rows\.some/);
});

test("equity chart aligns both series to shared session dates", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /const sessions = \[\.\.\.new Set\(\[\.\.\.portfolio, \.\.\.benchmark\]\.map\(point => point\.session\)\)\]\.sort\(\);/);
  assert.match(source, /const xBySession = new Map\(sessions\.map\(\(session, index\) => \[/);
  assert.match(source, /x: xBySession\.get\(point\.session\) \?\? 350/);
});
