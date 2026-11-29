import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";
import { runInNewContext } from "node:vm";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

test("empty backtest error responses use the safe fallback message", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");
  const messageSource = source.slice(source.indexOf("function safeMessage"), source.indexOf("\nfunction ChartDataTable"));
  const compiled = ts.transpileModule(`${messageSource}\nexports.safeMessage = safeMessage;`, {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText;
  const exports = {};
  runInNewContext(compiled, { exports });
  const fallback = "The request could not be completed. Check the inputs and try again.";

  assert.equal(exports.safeMessage(""), fallback);
  assert.equal(exports.safeMessage('{"detail":""}'), fallback);
  assert.equal(exports.safeMessage('{"detail":"   "}'), fallback);
  assert.equal(exports.safeMessage('{"detail":"Saved result not found."}'), "Saved result not found.");
});

test("unavailable performance metrics retain their labels alongside valid zero and numeric results", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");
  const metricSource = source.slice(source.indexOf("const metricNames"), source.indexOf("function recordedNumber"));
  const compiled = ts.transpileModule(`${metricSource}\nexports.MetricGrid = MetricGrid;`, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS },
  }).outputText;
  const exports = {};
  runInNewContext(compiled, { exports, require: createRequire(import.meta.url) });

  const html = renderToStaticMarkup(exports.MetricGrid({ values: {
    total_return: 0, annualized_return: null, sharpe_ratio: null, sortino_ratio: null,
    max_drawdown: 0, tracking_error: null, information_ratio: null, turnover: 0.5, profit_loss: -12.5,
  } }));

  for (const label of ["CAGR (252 sessions/year)", "Annualized Sharpe ratio", "Annualized Sortino ratio", "Annualized tracking error", "Annualized information ratio"]) {
    assert.ok(html.includes(`<dt>${label}</dt><dd>Unavailable</dd>`), `${label} should explain its unavailable value`);
  }
  assert.match(html, /<dt>Run-period return<\/dt><dd>0\.00%<\/dd>/);
  assert.match(html, /<dt>Run-period maximum drawdown<\/dt><dd>0\.00%<\/dd>/);
  assert.match(html, /<dt>Turnover \(traded notional \/ mean NAV\)<\/dt><dd>0\.500× mean NAV<\/dd>/);
  assert.match(html, /<dt>Run-period profit \/ loss<\/dt><dd>\$-12\.50<\/dd>/);
});

test("unfilled order outcomes remain visible without inflating the executed-fill count", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");
  const orderOutcomes = source.split("\n").find(line => line.includes("<h4>Order outcomes"));
  assert.ok(orderOutcomes);
  const compiled = ts.transpileModule(`exports.render = fills => (${orderOutcomes});`, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS },
  }).outputText;
  const exports = {};
  runInNewContext(compiled, { exports, require: createRequire(import.meta.url) });

  for (const quantities of [[0, 3, 10], [0], []]) {
    const fills = quantities.map((quantity, index) => ({
      fill: { session: "2024-01-03", symbol: `STOCK${index}`, side: "buy", requested_quantity: 10,
        filled_quantity: quantity, unfilled_quantity: 10 - quantity, fill_price: quantity ? 20 : null },
      fee: 0,
    }));
    const html = renderToStaticMarkup(exports.render(fills));

    assert.match(html, /<h4>Order outcomes /);
    assert.ok(html.includes(`<span>${quantities.filter(quantity => quantity > 0).length} executed fills</span>`));
    const rows = [...html.matchAll(/<tbody>(.*?)<\/tbody>/gs)].flatMap(([, body]) => [...body.matchAll(/<tr[^>]*>(.*?)<\/tr>/gs)].map(([, row]) => [...row.matchAll(/<td>(.*?)<\/td>/g)].map(([, cell]) => cell)));
    assert.equal(rows.length, fills.length, "unfilled orders should retain their rows");
    if (!fills.length) {
      assert.match(html, /No fills in this run\./);
      continue;
    }
    assert.match(html, /role="region" aria-label="Backtest order outcomes" tabindex="0"/);
    assert.match(html, /Executed, partially executed, and unfilled orders recorded for this backtest/);
    assert.match(html, /<th scope="col">UNFILLED SHARES<\/th>/);
    assert.deepEqual(rows.map(cells => cells[5]), fills.map(row => row.fill.unfilled_quantity.toFixed(4)));
  }
});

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

test("backtest results expose history and comparison refresh state", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /<section className="bt-results" aria-label="Backtest jobs and results" aria-busy=\{loading \|\| comparing\}>/);
});

test("run-history loading is announced to assistive technology", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /<p className="state" role="status" aria-live="polite">Loading saved runs…<\/p>/);
});

test("completed results expose persisted provenance and costs with a historical-simulation caveat", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /Historical simulation using the recorded inputs below; these results are not forecasts or evidence of future performance/);
  assert.match(source, /aria-label="Backtest provenance and execution assumptions"/);
  assert.match(source, /currentArtifact\.manifest\.code_revision/);
  assert.match(source, /currentArtifact\.manifest\.shared_core_version/);
  assert.match(source, /currentArtifact\.manifest\.input_bars_sha256/);
  assert.match(source, /currentArtifact\.manifest\.provider_labels/);
  assert.match(source, /currentArtifact\.manifest\.license_labels/);
  assert.match(source, /currentArtifact\.manifest\.data_origins/);
  assert.match(source, /currentArtifact\.manifest\.corporate_actions_statuses/);
  assert.match(source, /currentArtifact\.manifest\.parameters\.participation_rate/);
  assert.match(source, /currentArtifact\.manifest\.parameters\.commission_bps/);
  assert.match(source, /currentArtifact\.manifest\.parameters\.slippage_bps/);
  assert.match(source, /JSON\.stringify\(currentArtifact\.manifest\.parameters, null, 2\)/);
  assert.match(source, /currentArtifact\.manifest\.data_origins\?\.includes\("synthetic_generated"\) \|\| currentArtifact\.manifest\.provider_labels\?\.includes\("synthetic"\)/);
  assert.match(source, /Synthetic \/ test input data; this run is not market-performance evidence\./);
  assert.match(source, /aria-label="Backtest order outcomes"[\s\S]*?TOTAL TRANSACTION COST \(USD\)/);
});

test("volume participation accepts decimal rates within the API range", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /VOLUME PARTICIPATION<input type="number" min="0" max="1" step="any" value=\{participation\}/);
});

test("wide Backtesting tables are named keyboard-scrollable regions", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");
  const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");
  const wrappers = [...source.matchAll(/<div className="table-scroll"([^>]*)>/g)];

  assert.equal(wrappers.length, 4);
  assert.ok(wrappers.every(([, attributes]) =>
    /\brole="region"/.test(attributes) && /\baria-label=(?:"[^"]+"|\{`[^`]+`\})/.test(attributes) && /\btabIndex=\{0\}/.test(attributes),
  ));
  assert.match(source, /aria-label=\{`\$\{label\} plotted values table`\}/);
  assert.match(source, /aria-label="Completed backtest comparison results"/);
  assert.match(source, /aria-label="Backtest provenance and execution assumptions"/);
  assert.match(source, /aria-label="Backtest order outcomes"/);
  assert.match(styles, /\.backtesting-section \.table-scroll:focus-visible\{outline:2px solid var\(--green\);outline-offset:2px\}/);
});

test("operation and run-history errors remain visible independently", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /\{operationError && <p role="alert" className="bt-error">\{operationError\}<\/p>\}/);
  assert.match(source, /\{refreshError && <p role="alert" className="bt-error">\{refreshError\}<\/p>\}/);
});

test("failed run-history loads do not appear as an empty history", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /jobs\.length \? <label className="bt-job-select"[\s\S]*?: refreshError \? null : <p className="state empty">No saved backtests yet\./);
});

test("a refreshed history replaces a stale selection without revising an already empty selection", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /if \(!rows\.some\(item => item\.id === selectedJobIdRef\.current\)\) \{\s*const nextSelected = rows\[0\]\?\.id \?\? null;\s*if \(selectedJobIdRef\.current !== nextSelected\) \{\s*selectedJobIdRef\.current = nextSelected;\s*selectedJobRevision\.current \+= 1;\s*setSelected\(nextSelected\);/);
});

test("a refreshed history removes comparison selections for missing or no-longer-completed runs", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /const compareIdsRef = useRef\(compareIds\);/);
  assert.match(source, /const nextCompareIds = compareIdsRef\.current\.filter\(id => rows\.some\(item => item\.id === id && item\.status === "completed"\)\);\s*if \(nextCompareIds\.length !== compareIdsRef\.current\.length\) \{\s*compareIdsRef\.current = nextCompareIds;\s*\+\+compareRequest\.current;\s*setComparing\(false\);\s*setComparison\(null\);\s*setCompareIds\(nextCompareIds\);/);
  assert.doesNotMatch(source, /setCompareIds\(current => current\.filter\(/);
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

test("completed-result requests time out and abort when the selection changes or panel unmounts", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");
  const apiClient = readFileSync(new URL("./api-client.ts", import.meta.url), "utf8");
  const resultEffect = source.slice(source.indexOf("  useEffect(() => {\n    let cancelled = false;\n    setArtifact(null);"), source.indexOf("  async function submit(event: FormEvent)"));

  assert.match(resultEffect, /const controller = new AbortController\(\);[\s\S]*?setTimeout\(\(\) => controller\.abort\(\), 15000\)/);
  assert.match(resultEffect, /api\.getBacktestResult\(job\.id, controller\.signal\)/);
  assert.match(resultEffect, /Saved backtest results did not respond in time/);
  assert.match(resultEffect, /finally\(\(\) => window\.clearTimeout\(timeout\)\)/);
  assert.match(resultEffect, /return \(\) => \{ cancelled = true; window\.clearTimeout\(timeout\); controller\.abort\(\); \}/);
  assert.match(apiClient, /getBacktestResult: \(id: number, signal\?: AbortSignal\) => request<BacktestArtifact>\([\s\S]*?\{ signal \}\)/);
});

test("a submitted job keeps history polling through a transient refresh failure", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /const \[submittedJobId, setSubmittedJobId\] = useState<number \| null>\(null\)/);
  assert.match(source, /const active = submittedJobId !== null \|\| jobs\.some/);
  assert.match(source, /setSubmittedJobId\(created\.id\)/);
  assert.match(source, /jobs\.find\(item => item\.id === submittedJobId\)[\s\S]*?\["completed", "failed"\][\s\S]*?setSubmittedJobId\(null\)/);
});

test("a history response from before submission cannot replace the newly selected run", async () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");
  const refreshSource = source.slice(source.indexOf("  const refresh = useCallback"), source.indexOf("  useEffect(() => () => {"));
  const submitSource = source.slice(source.indexOf("  async function submit("), source.indexOf("  async function compareRuns(")).replace("event: FormEvent", "event");
  const oldHistory = [{ id: 1, status: "completed" }];
  const newHistory = [{ id: 2, status: "queued" }, ...oldHistory];
  const signals = [], displayed = [];
  const selectedJobIdRef = { current: 1 }, selectedJobRevision = { current: 0 };
  let finishOldPoll;
  let selected = selectedJobIdRef.current;
  const noop = () => {};
  const [refresh, submit] = runInNewContext(`${refreshSource}\n${submitSource}\n[refresh, submit]`, {
    api: {
      submitBacktest: async () => newHistory[0],
      listBacktests: (_status, signal) => {
        signals.push(signal);
        if (signals.length === 1) return new Promise(resolve => { finishOldPoll = resolve; });
        return Promise.resolve(newHistory);
      },
    },
    AbortController, window: { setTimeout: noop, clearTimeout: noop }, useCallback: callback => callback,
    refreshInProgress: { current: false }, refreshRequest: { current: 0 }, refreshController: { current: null },
    selectedJobIdRef, selectedJobRevision, artifactErrorRef: { current: null },
    safeMessage: () => "Request failed.",
    strategyId: "1", start: "2024-01-02", end: "2024-01-03", cash: "1000", participation: "0.01", commission: "1", slippage: "5",
    setSelected: id => { selected = id; }, setJobs: rows => displayed.push(rows),
    setSubmittedJobId: noop, setOperationError: noop, setBusy: noop, setRefreshError: noop, setLoading: noop, updateArtifactError: noop,
  });

  const pending = refresh();
  await submit({ preventDefault: noop });
  finishOldPoll(oldHistory);
  await pending;

  assert.equal(signals.length, 2);
  assert.equal(signals[0].aborted, true);
  assert.deepEqual(displayed, [newHistory]);
  assert.equal(selected, 2);
  assert.equal(selectedJobIdRef.current, 2);
  assert.equal(selectedJobRevision.current, 1);
});

test("a successful history poll retries a failed result read once for the unchanged completed selection", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /const selectedAtStart = selectedJobIdRef\.current;[\s\S]*?const selectionRevisionAtStart = selectedJobRevision\.current;[\s\S]*?const artifactErrorAtStart = artifactErrorRef\.current;/);
  assert.match(source, /if \(requestId !== refreshRequest\.current \|\| controller\.signal\.aborted \|\| refreshController\.current !== controller\) return;/);
  assert.match(source, /selectedJobId === selectedAtStart[\s\S]*?selectedJobRevision\.current === selectionRevisionAtStart[\s\S]*?failedArtifact === artifactErrorAtStart[\s\S]*?rows\.find\(item => item\.id === selectedJobId\)\?\.status === "completed"[\s\S]*?retryFailedArtifact \|\| !failedArtifact\.historyRetryUsed/);
  assert.match(source, /updateArtifactError\(\{ \.\.\.failedArtifact, historyRetryUsed: true \}\);[\s\S]*?setArtifactRetry\(current => current \+ 1\)/);
  assert.match(source, /historyRetryUsed: previousError\?\.jobId === job\.id \? previousError\.historyRetryUsed : false/);
  assert.match(source, /onClick=\{\(\) => void refresh\(true\)\}>Refresh<\/button>/);
  assert.match(source, /onClick=\{\(\) => \{ updateArtifactError\(null\); setArtifactRetry\(current => current \+ 1\); \}\}>Retry result<\/button>/);
  assert.match(source, /job\.status === "completed" && !currentArtifact && artifactError\?\.jobId !== job\.id[\s\S]*?role="status" aria-live="polite">Loading saved backtest results/);
  assert.match(source, /setInterval\(\(\) => \{ void refresh\(\); \}, 1500\)/);
  const refreshCatch = source.slice(source.indexOf("} catch (e) {", source.indexOf("const refresh = useCallback")), source.indexOf("} finally {", source.indexOf("const refresh = useCallback")));
  assert.doesNotMatch(refreshCatch, /setArtifactRetry/);
});

test("backtest comparisons show progress and prevent duplicate requests", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");
  const compareRuns = source.slice(source.indexOf("  async function compareRuns()"), source.indexOf("  const daily ="));

  assert.match(compareRuns, /setComparing\(true\)[\s\S]*?finally \{ if \(requestId === compareRequest\.current\) setComparing\(false\); \}/);
  assert.match(source, /disabled=\{compareIds\.length < 2 \|\| compareIds\.length > 4 \|\| comparing\}[\s\S]*?\{comparing \? "Comparing…" : "Compare runs"\}[\s\S]*?role="status" aria-live="polite">Comparing the selected runs/);
  assert.match(source, /\+\+compareRequest\.current; setComparing\(false\); setCompareIds/);
});

test("equity chart and accessible table align both series to sorted session dates", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /const sessions = \[\.\.\.new Set\(\[\.\.\.portfolio, \.\.\.benchmark\]\.map\(point => point\.session\)\)\]\.sort\(\);/);
  assert.match(source, /const xBySession = new Map\(sessions\.map\(\(session, index\) => \[/);
  assert.match(source, /x: xBySession\.get\(point\.session\) \?\? 350/);
  assert.match(source, /const tableRows = sessions\.map\(session => \{\s*const values = bySession\.get\(session\);[\s\S]*?return \[session,/);
  assert.match(source, /ChartDataTable label="Equity and SPY benchmark"[^\n]*rows=\{tableRows\}/);
});

test("dense charts select the nearest session and retain the full data tables", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /function nearestSessionIndex[\s\S]*?getScreenCTM\(\)[\s\S]*?Math\.round\(\(x - 12\) \* \(count - 1\) \/ 676\)/);
  assert.equal((source.match(/onPointerMove=\{event => \{ setKeyboardIndex\(null\); setHoverIndex\(nearestSessionIndex/g) ?? []).length, 2);
  assert.equal((source.match(/onPointerLeave=\{\(\) => setHoverIndex\(null\)\}/g) ?? []).length, 2);
  assert.equal((source.match(/className="chart-hit-area"/g) ?? []).length, 2);
  assert.equal((source.match(/className="chart-hover-label"/g) ?? []).length, 2);
  assert.doesNotMatch(source, /chart-points/);
  assert.match(source, /ChartDataTable label="Equity and SPY benchmark"[^\n]*rows=\{tableRows\}/);
  assert.match(source, /ChartDataTable label=\{label\}[^\n]*rows=\{values\.map/);
});

test("flat chart series stay visible away from the baseline", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.equal((source.match(/y: span === 0 \? 91\.5 : 164 -/g) ?? []).length, 2);
});

test("single-observation chart series render a visible point", () => {
  const source = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");

  assert.deepEqual([...source.matchAll(/(samples|portfolioPoints|benchmarkPoints)\.length === 1 && <circle className="chart-single-point"/g)].map(([, series]) => series), ["samples", "portfolioPoints", "benchmarkPoints"]);
});
