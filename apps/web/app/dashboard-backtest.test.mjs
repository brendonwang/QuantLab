import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { dashboardAlertSummary, latestCompletedBacktest, recentDashboardAlerts } from "./dashboard-backtest.ts";

test("latest completed lookup selects the most recently finished completed run", async () => {
  const completedEarlier = {
    id: 52,
    status: "completed",
    created_at: "2025-01-02T10:00:00Z",
    finished_at: "2025-01-02T12:00:00Z",
  };
  const completedLater = {
    id: 51,
    status: "completed",
    created_at: "2025-01-02T09:00:00Z",
    finished_at: "2025-01-02T13:00:00Z",
  };
  let requestedStatus;
  const latest = await latestCompletedBacktest(async status => {
    requestedStatus = status;
    return [completedEarlier, completedLater];
  });

  assert.equal(requestedStatus, "completed");
  assert.equal(latest, completedLater);
});

test("latest completed lookup falls back to creation time and uses ID to break ties", async () => {
  const earlierId = { id: 51, status: "completed", created_at: "2025-01-02T09:00:00Z", finished_at: null };
  const laterId = { id: 52, status: "completed", created_at: "2025-01-02T09:00:00Z", finished_at: null };
  const latest = await latestCompletedBacktest(async () => [earlierId, laterId]);

  assert.equal(latest, laterId);
});

test("dashboard strategy attribution uses the independently selected completed run", () => {
  const overview = readFileSync(new URL("./backtest-overview.tsx", import.meta.url), "utf8");

  assert.match(overview, /setLatestCompletedJob\(latestCompleted\)/);
  assert.match(overview, /: !completedBacktestsLoaded \? <span>Completed backtest selection unavailable\.<\/span> : !latestCompletedJob \?/);
  assert.match(overview, /!latestCompletedJob \? <span>Each backtest selects/);
  assert.doesNotMatch(overview, /error && !jobs\.length \? <span>Backtest history unavailable/);
  assert.doesNotMatch(overview, /jobs\.find\(job => job\.status === "completed"\)/);
});

test("dashboard backtest summary announces selection and result loading independently", () => {
  const overview = readFileSync(new URL("./backtest-overview.tsx", import.meta.url), "utf8");
  const summary = overview.match(/<div className="equity-empty">([\s\S]*?)<button className="overview-refresh"/)?.[1];

  assert.ok(summary);
  assert.equal([...summary.matchAll(/<strong role="status" aria-live="polite">/g)].length, 6);
  assert.match(overview, /const backtestSummaryLoading = completedBacktestsLoading \|\| resultLoading/);
  assert.match(overview, /aria-busy=\{backtestSummaryLoading\}/);
  assert.match(summary, /backtestSummaryLoading \?/);
  assert.match(overview, /completedBacktestsLoaded \? <><strong role="status" aria-live="polite">No completed backtest results yet/);
});

test("dashboard keeps backtest history, selection, and result errors scoped", () => {
  const overview = readFileSync(new URL("./backtest-overview.tsx", import.meta.url), "utf8");
  const summary = overview.match(/<div className="equity-empty">([\s\S]*?)<button className="overview-refresh"/)?.[1];
  const history = overview.match(/<div className="activity-item"><h3>Recent backtests<\/h3>([\s\S]*?)<\/div>/)?.[1];

  assert.ok(summary);
  assert.ok(history);
  assert.match(overview, /const \[backtestHistoryError, setBacktestHistoryError\]/);
  assert.match(overview, /const \[completedBacktestsError, setCompletedBacktestsError\]/);
  assert.match(overview, /const \[resultError, setResultError\]/);
  assert.match(history, /backtestHistoryError/);
  assert.doesNotMatch(history, /completedBacktestsError|resultError/);
  assert.match(summary, /result \?/);
  assert.match(summary, /completedBacktestsError/);
  assert.match(summary, /resultError/);
  assert.doesNotMatch(summary, /backtestHistoryError/);
});

test("dashboard preserves backtest loading cancellation guards", () => {
  const overview = readFileSync(new URL("./backtest-overview.tsx", import.meta.url), "utf8");

  assert.match(overview, /if \(!cancelled\) setJobs\(rows\)/);
  assert.match(overview, /if \(!cancelled\) setBacktestHistoryLoading\(false\)/);
  assert.match(overview, /if \(!cancelled\) setResult\(artifact\)/);
  assert.match(overview, /if \(!cancelled\) setResultError\(/);
  assert.match(overview, /if \(!cancelled\) setResultLoading\(false\)/);
});

test("dashboard regions expose loading state to assistive technology", () => {
  const overview = readFileSync(new URL("./backtest-overview.tsx", import.meta.url), "utf8");

  assert.match(overview, /<section className="dashboard-panel" aria-label="Latest persisted backtest performance" aria-busy=\{backtestSummaryLoading\}>/);
  assert.match(overview, /<section className="activity-grid" aria-label="Recent research and paper-trading activity" aria-busy=\{loading \|\| backtestHistoryLoading \|\| completedBacktestsLoading \|\| paperAccountLoading\}>/);
});

test("dashboard activity items are navigable headings", () => {
  const overview = readFileSync(new URL("./backtest-overview.tsx", import.meta.url), "utf8");
  const activity = overview.match(/<section className="activity-grid"[\s\S]*?<\/section>/)?.[0];

  assert.ok(activity);
  assert.equal([...activity.matchAll(/<h3>/g)].length, 7);
  assert.doesNotMatch(activity, /<strong>/);
});

test("dashboard activity separators match its incomplete final grid row", () => {
  const overview = readFileSync(new URL("./backtest-overview.tsx", import.meta.url), "utf8");
  const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");
  const activity = overview.match(/<section className="activity-grid"[\s\S]*?<\/section>/)?.[0];

  assert.ok(activity);
  assert.equal([...activity.matchAll(/className="activity-item"/g)].length, 7);
  assert.match(styles, /\.activity-item:last-child\{border-bottom:0\}/);
  assert.doesNotMatch(styles, /\.activity-item:nth-last-child/);
});

test("dashboard mobile metrics keep a full separator before the final single cell", () => {
  const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");

  assert.match(
    styles,
    /@media\(max-width:600px\)\{\.metrics-grid>div:nth-child\(even\):nth-last-child\(2\)\{border-bottom:1px solid var\(--line\)\}\}/,
  );
});

test("dashboard activity rows wrap long values without clipping", () => {
  const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");

  assert.match(styles, /\.overview-job-list li\{min-width:0;[^}]*flex-wrap:wrap/);
  assert.match(styles, /\.overview-job-list li>\*\{min-width:0;overflow-wrap:anywhere\}/);
  assert.match(styles, /\.activity-item:has\(\.overview-job-list\)\{[^}]*min-width:0\}/);
});

test("dashboard keeps a loaded completed result visible when history fails", () => {
  const overview = readFileSync(new URL("./backtest-overview.tsx", import.meta.url), "utf8");
  const summary = overview.match(/<div className="equity-empty">([\s\S]*?)<button className="overview-refresh"/)?.[1];

  assert.ok(summary);
  assert.ok(summary.indexOf("result ?") < summary.indexOf("completedBacktestsError"));
  assert.ok(summary.indexOf("result ?") < summary.indexOf("resultError"));
});

test("dashboard identifies persisted synthetic backtests as test data", () => {
  const overview = readFileSync(new URL("./backtest-overview.tsx", import.meta.url), "utf8");

  assert.match(overview, /result\?\.manifest\?\.data_origins\?\.includes\("synthetic_generated"\)/);
  assert.match(overview, /usesSyntheticData && <span>Synthetic \/ test input data; this run is not market-performance evidence\.<\/span>/);
});

test("dashboard recognizes legacy synthetic provider labels when origins are unspecified", () => {
  const overview = readFileSync(new URL("./backtest-overview.tsx", import.meta.url), "utf8");

  assert.match(overview, /result\?\.manifest\?\.data_origins\?\.includes\("synthetic_generated"\) \|\| result\?\.manifest\?\.provider_labels\?\.includes\("synthetic"\) \|\| false/);
  const migratedManifest = { data_origins: ["unspecified"], provider_labels: ["synthetic"] };
  assert.equal(Boolean(migratedManifest.data_origins.includes("synthetic_generated") || migratedManifest.provider_labels.includes("synthetic")), true);
});

test("dashboard activity does not wait for paper-account detail to finish loading", () => {
  const overview = readFileSync(new URL("./backtest-overview.tsx", import.meta.url), "utf8");

  assert.doesNotMatch(overview, /await Promise\.all\(pendingDetails\)/);
  assert.match(overview, /setPaperAccountLoading\(true\)/);
  assert.match(overview, /paperAccountLoading \? <span role="status" aria-live="polite">Loading account detail…<\/span>/);
  assert.match(overview, /paperAccountLoading \? <span role="status" aria-live="polite">Loading simulated fills…<\/span>/);
});

test("dashboard alerts list recent persisted backtest and experiment failures without details", () => {
  const alerts = recentDashboardAlerts(
    [
      {
        id: 7,
        status: "failed",
        created_at: "2025-01-02T10:00:00Z",
        finished_at: "2025-01-02T10:05:00Z",
        error: "secret path",
      },
      {
        id: 8,
        status: "completed",
        created_at: "2025-01-03T10:00:00Z",
        finished_at: "2025-01-03T10:05:00Z",
      },
    ],
    [
      { id: 12, status: "failed", created_at: "2025-01-04T10:00:00Z" },
      { id: 13, status: "completed", created_at: "2025-01-05T10:00:00Z" },
    ],
  );

  assert.deepEqual(alerts, [
    {
      id: "experiment-12",
      label: "Experiment #12 failed",
      href: "#research-models",
      occurredAt: "2025-01-04T10:00:00Z",
    },
    {
      id: "backtest-7",
      label: "Backtest #7 failed",
      href: "#backtesting",
      occurredAt: "2025-01-02T10:05:00Z",
    },
  ]);
  assert.doesNotMatch(JSON.stringify(alerts), /secret path/);
});

test("dashboard alerts keep the available source when the other source fails", () => {
  const summary = dashboardAlertSummary(
    [{ id: 7, status: "failed", created_at: "2025-01-02T10:00:00Z", finished_at: null }],
    null,
  );

  assert.equal(summary.incomplete, true);
  assert.deepEqual(summary.alerts, [
    {
      id: "backtest-7",
      label: "Backtest #7 failed",
      href: "#backtesting",
      occurredAt: "2025-01-02T10:00:00Z",
    },
  ]);
});

test("dashboard alerts do not claim a complete no-failure result when a source fails", () => {
  const unavailable = dashboardAlertSummary(null, null);
  const partial = dashboardAlertSummary(null, []);
  const complete = dashboardAlertSummary([], []);
  const overview = readFileSync(new URL("./backtest-overview.tsx", import.meta.url), "utf8");

  assert.deepEqual(unavailable, { alerts: null, incomplete: false });
  assert.deepEqual(partial, { alerts: [], incomplete: true });
  assert.deepEqual(complete, { alerts: [], incomplete: false });
  assert.match(overview, /alertsIncomplete \? \(\s*<span role="alert">Some alert sources could not be loaded, so a complete failure summary is unavailable\./);
  assert.match(overview, /No recent backtest or model experiment failures\./);
});
