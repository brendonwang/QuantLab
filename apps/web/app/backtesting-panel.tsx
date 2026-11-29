"use client";

import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { api, BacktestArtifact, BacktestJob, Strategy } from "./api-client";
import { backtestExportAvailable } from "./backtest-export-rights.mjs";
import SectionHeading from "./section-heading";

function safeMessage(value: unknown) {
  if (typeof value !== "string") return "The request could not be completed. Try again.";
  try { const parsed = JSON.parse(value); value = parsed.detail ?? parsed.message ?? ""; } catch { /* plain API text */ }
  return typeof value === "string" && value.trim().length > 0 && value.length < 220 && !/traceback|stack| at .*\(|\/Users\/|\/home\//i.test(value)
    ? value : "The request could not be completed. Check the inputs and try again.";
}

function ChartDataTable({ label, headers, rows }: { label: string; headers: string[]; rows: (string | number)[][] }) {
  return <details><summary>View {label} data</summary><div className="table-scroll" role="region" aria-label={`${label} plotted values table`} tabIndex={0}><table><caption>{label} plotted values</caption><thead><tr>{headers.map(header => <th key={header} scope="col">{header}</th>)}</tr></thead><tbody>{rows.map((row, index) => <tr key={index}>{row.map((value, cell) => cell === 0 ? <th key={cell} scope="row">{value}</th> : <td key={cell}>{value}</td>)}</tr>)}</tbody></table></div></details>;
}

function nearestSessionIndex(svg: SVGSVGElement, clientX: number, clientY: number, count: number) {
  const matrix = svg.getScreenCTM();
  if (!matrix || count === 0) return null;
  const pointer = svg.createSVGPoint();
  pointer.x = clientX;
  pointer.y = clientY;
  const x = pointer.matrixTransform(matrix.inverse()).x;
  return Math.max(0, Math.min(count - 1, Math.round((x - 12) * (count - 1) / 676)));
}

function nextChartSessionIndex(key: string, current: number | null, count: number) {
  if (count === 0) return null;
  if (key === "Home") return 0;
  if (key === "End") return count - 1;
  if (key !== "ArrowLeft" && key !== "ArrowRight") return null;
  const direction = key === "ArrowRight" ? 1 : -1;
  return Math.max(0, Math.min(count - 1, (current ?? (direction > 0 ? -1 : count)) + direction));
}

function LineChart({ values, label, color }: { values: { session: string; value: number }[]; label: string; color: string }) {
  const [hoverIndex, setHoverIndex] = useState<number | null>(null);
  const [keyboardIndex, setKeyboardIndex] = useState<number | null>(null);
  if (!values.length) return <div className="chart-empty">No persisted observations.</div>;
  const amounts = values.map(point => point.value), min = Math.min(...amounts), max = Math.max(...amounts), span = max - min;
  const samples = values.map((point, index) => ({
    ...point,
    x: values.length === 1 ? 350 : 12 + index * 676 / (values.length - 1),
    y: span === 0 ? 91.5 : 164 - (point.value - min) / span * 145,
  }));
  const points = samples.map(point => `${point.x},${point.y}`).join(" ");
  const hovered = hoverIndex === null ? undefined : samples[hoverIndex];
  return <><svg className="backtest-chart" viewBox="0 0 700 180" role="img" aria-label={label} tabIndex={0} aria-keyshortcuts="ArrowLeft ArrowRight Home End" onKeyDown={event => { const next = nextChartSessionIndex(event.key, keyboardIndex ?? hoverIndex, samples.length); if (next !== null) { event.preventDefault(); setHoverIndex(next); setKeyboardIndex(next); } }} onBlur={() => { setHoverIndex(null); setKeyboardIndex(null); }} onPointerMove={event => { setKeyboardIndex(null); setHoverIndex(nearestSessionIndex(event.currentTarget, event.clientX, event.clientY, samples.length)); }} onPointerLeave={() => setHoverIndex(null)}><line x1="12" y1="164" x2="688" y2="164" className="chart-grid"/><polyline points={points} fill="none" stroke={color} strokeWidth="2" vectorEffect="non-scaling-stroke"/>{samples.length === 1 && <circle className="chart-single-point" cx={samples[0].x} cy={samples[0].y} r="3" fill={color}/>}<rect className="chart-hit-area" x="12" y="19" width="676" height="145" fill="transparent" pointerEvents="all"/>{hovered && <g className="chart-hover" aria-hidden="true" pointerEvents="none"><line x1={hovered.x} y1="19" x2={hovered.x} y2="164" className="chart-hover-guide"/><circle cx={hovered.x} cy={hovered.y} r="4" className="chart-hover-point" fill={color}/><text x="350" y="27" textAnchor="middle" className="chart-hover-label"><tspan>{hovered.session}</tspan><tspan x="350" dy="12">Drawdown: {(hovered.value * 100).toFixed(2)}%</tspan></text></g>}<text x="12" y="12" className="chart-label">{(max * 100).toLocaleString(undefined,{maximumFractionDigits:2})}%</text><text x="12" y="178" className="chart-label">{(min * 100).toLocaleString(undefined,{maximumFractionDigits:2})}%</text></svg><span className="bt-chart-announcement" role="status" aria-live="polite" aria-atomic="true">{keyboardIndex === null ? "" : `${samples[keyboardIndex].session}. Drawdown ${(samples[keyboardIndex].value * 100).toFixed(2)} percent.`}</span><ChartDataTable label={label} headers={["Session", "Drawdown"]} rows={values.map(point => [point.session, `${(point.value * 100).toFixed(2)}%`])} /></>;
}
export function EquityChart({ portfolio, benchmark }: { portfolio: { session: string; equity: number }[]; benchmark: { session: string; equity: number }[] }) {
  const [hoverIndex, setHoverIndex] = useState<number | null>(null);
  const [keyboardIndex, setKeyboardIndex] = useState<number | null>(null);
  if (!portfolio.length) return <div className="chart-empty">No persisted portfolio observations.</div>;
  const values = [...portfolio, ...benchmark].map(point => point.equity), min = Math.min(...values), max = Math.max(...values), span = max - min;
  const sessions = [...new Set([...portfolio, ...benchmark].map(point => point.session))].sort();
  const xBySession = new Map(sessions.map((session, index) => [
    session,
    sessions.length === 1 ? 350 : 12 + index * 676 / (sessions.length - 1),
  ]));
  const coordinates = (series: { session: string; equity: number }[]) => series.map(point => ({
    x: xBySession.get(point.session) ?? 350,
    y: span === 0 ? 91.5 : 164 - (point.equity - min) / span * 145,
    ...point,
  }));
  const portfolioPoints = coordinates(portfolio), benchmarkPoints = coordinates(benchmark);
  const line = (series: { x: number; y: number }[]) => series.map(point => `${point.x},${point.y}`).join(" ");
  const portfolioBySession = new Map(portfolioPoints.map(point => [point.session, point]));
  const benchmarkBySession = new Map(benchmarkPoints.map(point => [point.session, point]));
  const bySession = new Map<string, { portfolio?: number; benchmark?: number }>();
  for (const point of portfolio) bySession.set(point.session, { ...bySession.get(point.session), portfolio: point.equity });
  for (const point of benchmark) bySession.set(point.session, { ...bySession.get(point.session), benchmark: point.equity });
  const tableRows = sessions.map(session => {
    const values = bySession.get(session);
    return [session, values?.portfolio === undefined ? "—" : `$${values.portfolio.toFixed(2)}`, values?.benchmark === undefined ? "—" : `$${values.benchmark.toFixed(2)}`];
  });
  const hoveredSession = hoverIndex === null ? undefined : sessions[hoverIndex];
  const hoveredX = hoveredSession === undefined ? undefined : xBySession.get(hoveredSession);
  const hoveredValues = hoveredSession === undefined ? undefined : bySession.get(hoveredSession);
  const hoveredPortfolio = hoveredSession === undefined ? undefined : portfolioBySession.get(hoveredSession);
  const hoveredBenchmark = hoveredSession === undefined ? undefined : benchmarkBySession.get(hoveredSession);
  return <><svg className="backtest-chart" viewBox="0 0 700 180" role="img" aria-label={benchmarkPoints.length ? "Portfolio and SPY benchmark equity over time" : "Portfolio equity over time"} tabIndex={0} aria-keyshortcuts="ArrowLeft ArrowRight Home End" onKeyDown={event => { const next = nextChartSessionIndex(event.key, keyboardIndex ?? hoverIndex, sessions.length); if (next !== null) { event.preventDefault(); setHoverIndex(next); setKeyboardIndex(next); } }} onBlur={() => { setHoverIndex(null); setKeyboardIndex(null); }} onPointerMove={event => { setKeyboardIndex(null); setHoverIndex(nearestSessionIndex(event.currentTarget, event.clientX, event.clientY, sessions.length)); }} onPointerLeave={() => setHoverIndex(null)}><line x1="12" y1="164" x2="688" y2="164" className="chart-grid"/><polyline points={line(portfolioPoints)} fill="none" stroke="#9bd5b1" strokeWidth="2" vectorEffect="non-scaling-stroke"/>{portfolioPoints.length === 1 && <circle className="chart-single-point" cx={portfolioPoints[0].x} cy={portfolioPoints[0].y} r="3" fill="#9bd5b1"/>}{benchmarkPoints.length > 0 && <polyline points={line(benchmarkPoints)} fill="none" stroke="#91a5d8" strokeWidth="2" vectorEffect="non-scaling-stroke"/>}{benchmarkPoints.length === 1 && <circle className="chart-single-point" cx={benchmarkPoints[0].x} cy={benchmarkPoints[0].y} r="3" fill="#91a5d8"/>}<rect className="chart-hit-area" x="12" y="19" width="676" height="145" fill="transparent" pointerEvents="all"/>{hoveredSession !== undefined && hoveredX !== undefined && <g className="chart-hover" aria-hidden="true" pointerEvents="none"><line x1={hoveredX} y1="19" x2={hoveredX} y2="164" className="chart-hover-guide"/>{hoveredPortfolio && <circle cx={hoveredPortfolio.x} cy={hoveredPortfolio.y} r="4" className="chart-hover-point" fill="#9bd5b1"/>}{hoveredBenchmark && <circle cx={hoveredBenchmark.x} cy={hoveredBenchmark.y} r="4" className="chart-hover-point" fill="#91a5d8"/>}<text x="350" y="27" textAnchor="middle" className="chart-hover-label"><tspan>{hoveredSession}</tspan><tspan x="350" dy="12">Portfolio: {hoveredValues?.portfolio === undefined ? "—" : `$${hoveredValues.portfolio.toFixed(2)}`} · SPY: {hoveredValues?.benchmark === undefined ? "—" : `$${hoveredValues.benchmark.toFixed(2)}`}</tspan></text></g>}<text x="12" y="12" className="chart-label">${max.toLocaleString(undefined,{maximumFractionDigits:2})}</text><text x="12" y="178" className="chart-label">${min.toLocaleString(undefined,{maximumFractionDigits:2})}</text></svg><span className="bt-chart-announcement" role="status" aria-live="polite" aria-atomic="true">{keyboardIndex === null ? "" : `${sessions[keyboardIndex]}. Portfolio equity ${bySession.get(sessions[keyboardIndex])?.portfolio?.toFixed(2) ?? "unavailable"} USD. SPY benchmark equity ${bySession.get(sessions[keyboardIndex])?.benchmark?.toFixed(2) ?? "unavailable"} USD.`}</span><ChartDataTable label="Equity and SPY benchmark" headers={["Session", "Portfolio equity (USD)", "SPY benchmark equity (USD)"]} rows={tableRows} /></>;
}

const metricNames: Record<string, string> = { total_return: "Run-period return", annualized_return: "CAGR (252 sessions/year)", annualized_volatility: "Annualized volatility (252 sessions/year)", sharpe_ratio: "Annualized Sharpe ratio", sortino_ratio: "Annualized Sortino ratio", calmar_ratio: "Calmar ratio", max_drawdown: "Run-period maximum drawdown", turnover: "Turnover (traded notional / mean NAV)", exposure: "Mean equity exposure", win_rate: "Winning sell fills", profit_loss: "Run-period profit / loss", benchmark_relative_return: "Return vs SPY (percentage points)", tracking_error: "Annualized tracking error", information_ratio: "Annualized information ratio" };
const percentMetrics = new Set(["total_return", "annualized_return", "annualized_volatility", "max_drawdown", "exposure", "win_rate", "benchmark_relative_return", "tracking_error"]);
function MetricGrid({ values }: { values: Record<string, number | null> }) {
  return <dl className="bt-metrics">{Object.entries(values).map(([key,value]) => <div key={key}><dt>{metricNames[key] ?? key.replaceAll("_", " ")}</dt><dd>{typeof value !== "number" || !Number.isFinite(value) ? "Unavailable" : key === "benchmark_relative_return" ? `${(value * 100).toFixed(2)} pp` : percentMetrics.has(key) ? `${(value * 100).toFixed(2)}%` : key === "turnover" ? `${value.toFixed(3)}× mean NAV` : key === "profit_loss" ? `$${value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : value.toFixed(3)}</dd></div>)}</dl>;
}

function recordedNumber(value: unknown, format: (number: number) => string) {
  return typeof value === "number" && Number.isFinite(value) ? format(value) : "Unavailable";
}

function recordedLabels(value: string[] | undefined) {
  return value?.length ? value.join(", ") : "Unavailable";
}

export default function BacktestingPanel({ strategies, strategiesLoaded, demoBacktest, onCompleted }: { strategies: Strategy[]; strategiesLoaded: boolean; demoBacktest?: { strategyId: number; start: string; end: string } | null; onCompleted: () => void }) {
  const [jobs, setJobs] = useState<BacktestJob[]>([]), [selected, setSelected] = useState<number | null>(null), [artifact, setArtifact] = useState<{ jobId: number; value: BacktestArtifact } | null>(null);
  const [artifactError, setArtifactError] = useState<{ jobId: number; message: string; historyRetryUsed: boolean } | null>(null), [artifactRetry, setArtifactRetry] = useState(0);
  const artifactErrorRef = useRef(artifactError);
  const updateArtifactError = useCallback((value: typeof artifactError) => { artifactErrorRef.current = value; setArtifactError(value); }, []);
  const selectedJobIdRef = useRef<number | null>(null), selectedJobRevision = useRef(0);
  const refreshRequest = useRef(0);
  const refreshInProgress = useRef(false);
  const refreshController = useRef<AbortController | null>(null);
  const compareRequest = useRef(0);
  const [compareIds, setCompareIds] = useState<number[]>([]), [comparison, setComparison] = useState<Awaited<ReturnType<typeof api.compareBacktests>> | null>(null), [comparing, setComparing] = useState(false);
  const compareIdsRef = useRef(compareIds);
  const [loading, setLoading] = useState(true), [busy, setBusy] = useState(false), [refreshError, setRefreshError] = useState(""), [operationError, setOperationError] = useState("");
  const [strategyId, setStrategyId] = useState(""), [start, setStart] = useState("2024-01-01"), [end, setEnd] = useState("2024-12-31");
  const [cash, setCash] = useState("100000"), [participation, setParticipation] = useState("0.01"), [commission, setCommission] = useState("1"), [slippage, setSlippage] = useState("5");
  const [submittedJobId, setSubmittedJobId] = useState<number | null>(null);
  useEffect(() => { if (demoBacktest) { setStrategyId(String(demoBacktest.strategyId)); setStart(demoBacktest.start); setEnd(demoBacktest.end); } }, [demoBacktest]);
  const refresh = useCallback(async (retryFailedArtifact = false) => {
    if (refreshInProgress.current) return;
    refreshInProgress.current = true;
    const requestId = ++refreshRequest.current;
    const selectedAtStart = selectedJobIdRef.current;
    const selectionRevisionAtStart = selectedJobRevision.current;
    const artifactErrorAtStart = artifactErrorRef.current;
    const controller = new AbortController();
    refreshController.current = controller;
    const timeout = window.setTimeout(() => controller.abort(), 15000);
    try {
      const rows = await api.listBacktests(undefined, controller.signal);
      if (requestId !== refreshRequest.current || controller.signal.aborted || refreshController.current !== controller) return;
      setJobs(rows);
      const nextCompareIds = compareIdsRef.current.filter(id => rows.some(item => item.id === id && item.status === "completed"));
      if (nextCompareIds.length !== compareIdsRef.current.length) {
        compareIdsRef.current = nextCompareIds;
        ++compareRequest.current;
        setComparing(false);
        setComparison(null);
        setCompareIds(nextCompareIds);
      }
      if (!rows.some(item => item.id === selectedJobIdRef.current)) {
        const nextSelected = rows[0]?.id ?? null;
        if (selectedJobIdRef.current !== nextSelected) {
          selectedJobIdRef.current = nextSelected;
          selectedJobRevision.current += 1;
          setSelected(nextSelected);
        }
      }
      setRefreshError("");
      const selectedJobId = selectedJobIdRef.current;
      const failedArtifact = artifactErrorRef.current;
      if (
        selectedJobId === selectedAtStart &&
        selectedJobRevision.current === selectionRevisionAtStart &&
        failedArtifact === artifactErrorAtStart &&
        failedArtifact?.jobId === selectedJobId &&
        rows.find(item => item.id === selectedJobId)?.status === "completed" &&
        (retryFailedArtifact || !failedArtifact.historyRetryUsed)
      ) {
        updateArtifactError({ ...failedArtifact, historyRetryUsed: true });
        setArtifactRetry(current => current + 1);
      }
    } catch (e) {
      if (requestId === refreshRequest.current) {
        setRefreshError(controller.signal.aborted ? "Run history did not respond in time. Try refreshing again." : safeMessage(e instanceof Error ? e.message : ""));
      }
    } finally {
      window.clearTimeout(timeout);
      if (refreshController.current === controller) {
        refreshController.current = null;
        refreshInProgress.current = false;
      }
      if (requestId === refreshRequest.current) setLoading(false);
    }
  }, [updateArtifactError]);
  useEffect(() => () => {
    refreshRequest.current += 1;
    refreshController.current?.abort();
    refreshController.current = null;
    refreshInProgress.current = false;
  }, []);
  useEffect(() => { void refresh(); }, [refresh]);
  const active = submittedJobId !== null || jobs.some(j => ["queued", "running"].includes(j.status));
  useEffect(() => { if (!active) return; const timer = window.setInterval(() => { void refresh(); }, 1500); return () => window.clearInterval(timer); }, [active, refresh]);
  const job = jobs.find(j => j.id === selected) ?? null;
  const currentArtifact = artifact && job && artifact.jobId === job.id ? artifact.value : null;
  useEffect(() => {
    const submitted = jobs.find(item => item.id === submittedJobId);
    if (!submitted || !["completed", "failed"].includes(submitted.status)) return;
    setSubmittedJobId(null);
    if (submitted.status === "completed") onCompleted();
  }, [jobs, onCompleted, submittedJobId]);
  useEffect(() => {
    let cancelled = false;
    setArtifact(null);
    if (!job || job.status !== "completed") { updateArtifactError(null); return; }
    if (artifactErrorRef.current?.jobId !== job.id) updateArtifactError(null);
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 15000);
    api.getBacktestResult(job.id, controller.signal)
      .then(value => { if (!cancelled) { setArtifact({ jobId: job.id, value }); updateArtifactError(null); } })
      .catch(e => {
        if (!cancelled) {
          const previousError = artifactErrorRef.current;
          updateArtifactError({
            jobId: job.id,
            message: controller.signal.aborted ? "Saved backtest results did not respond in time. Try again." : safeMessage(e instanceof Error ? e.message : ""),
            historyRetryUsed: previousError?.jobId === job.id ? previousError.historyRetryUsed : false,
          });
        }
      })
      .finally(() => window.clearTimeout(timeout));
    return () => { cancelled = true; window.clearTimeout(timeout); controller.abort(); };
  }, [job?.id, job?.status, artifactRetry, updateArtifactError]);
  async function submit(event: FormEvent) {
    event.preventDefault(); setOperationError(""); setBusy(true);
    try {
      const created = await api.submitBacktest({
        strategy_id: Number(strategyId), start, end, initial_cash: Number(cash),
        participation_rate: Number(participation), commission_bps: Number(commission), slippage_bps: Number(slippage),
      });
      // A history request started before submission can omit the newly selected run.
      refreshController.current?.abort();
      refreshInProgress.current = false;
      setSubmittedJobId(created.id);
      selectedJobIdRef.current = created.id;
      selectedJobRevision.current += 1;
      setSelected(created.id);
      await refresh();
    } catch (e) {
      setOperationError(safeMessage(e instanceof Error ? e.message : ""));
    } finally {
      setBusy(false);
    }
  }
  async function compareRuns() {
    const requestId = ++compareRequest.current;
    setOperationError(""); setComparison(null); setComparing(true);
    try { const result = await api.compareBacktests(compareIds); if (requestId === compareRequest.current) setComparison(result); } catch (e) { if (requestId === compareRequest.current) setOperationError(safeMessage(e instanceof Error ? e.message : "")); } finally { if (requestId === compareRequest.current) setComparing(false); }
  }
  const daily = currentArtifact?.result.daily ?? [];
  const exportAvailable = currentArtifact !== null && backtestExportAvailable(currentArtifact.manifest);
  let peak = 0;
  const drawdown = daily.map(point => { peak = Math.max(peak, point.equity); return peak ? point.equity / peak - 1 : 0; });
  const fills = currentArtifact?.result.final_ledger.fills ?? [];
  return <section className="backtesting-section" id="backtesting" aria-labelledby="backtesting-title">
    <SectionHeading index="05" title="Backtesting" titleId="backtesting-title" aside={<span className="count">PERSISTED JOBS</span>} />
    <div className="bt-layout">
      <section className="bt-form" aria-label="Configure backtest"><h3>New run</h3><p>Runs use the strategy version saved when the job is submitted.</p>
        {strategiesLoaded && !strategies.some(s => !s.archived) && <p className="state empty">Create a saved strategy before running a backtest. <a href="#strategies">Go to Strategies</a></p>}
        <form onSubmit={submit}>
          <label htmlFor="bt-strategy">STRATEGY</label><select id="bt-strategy" value={strategyId} onChange={e => setStrategyId(e.target.value)} required><option value="">Choose a saved strategy</option>{strategies.filter(s => !s.archived).map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select>
          <div className="bt-fields"><label>START DATE<input type="date" value={start} onChange={e => setStart(e.target.value)} required /></label><label>END DATE<input type="date" value={end} onChange={e => setEnd(e.target.value)} required /></label>
          <label>INITIAL CASH ($)<input type="number" min="1" step="any" value={cash} onChange={e => setCash(e.target.value)} required /></label><label>VOLUME PARTICIPATION<input type="number" min="0" max="1" step="any" value={participation} onChange={e => setParticipation(e.target.value)} required /></label>
          <label>COMMISSION (BPS)<input type="number" min="0" step="any" value={commission} onChange={e => setCommission(e.target.value)} required /></label><label>SLIPPAGE (BPS)<input type="number" min="0" step="any" value={slippage} onChange={e => setSlippage(e.target.value)} required /></label></div>
          <p className="bt-note">Eligibility is evaluated from the strategy’s explicit per-session membership snapshot. Historical sessions are not assigned today’s universe retroactively. Opening-price fills are simulated approximations.</p>
          <button className="market-button" disabled={busy || !strategies.some(s => String(s.id) === strategyId && !s.archived) || start > end}>{busy ? "Submitting…" : "Run backtest"}</button>
        </form>
      </section>
      <section className="bt-results" aria-label="Backtest jobs and results" aria-busy={loading || comparing}>
        <div className="bt-job-head"><h3>Run history</h3><button type="button" className="bt-refresh" onClick={() => void refresh(true)}>Refresh</button></div>
        {loading ? <p className="state" role="status" aria-live="polite">Loading saved runs…</p> : jobs.length ? <label className="bt-job-select">SELECT RUN<select value={selected ?? ""} onChange={e => { const id = Number(e.target.value); selectedJobIdRef.current = id; selectedJobRevision.current += 1; setSelected(id); }}>{jobs.map(item => <option key={item.id} value={item.id}>#{item.id} · {item.status} · {new Date(item.created_at).toLocaleString()}</option>)}</select></label> : refreshError ? null : <p className="state empty">No saved backtests yet.</p>}
        {jobs.some(item => item.status === "completed") && <div className="bt-compare"><h4>Compare completed runs</h4><p>Select 2–4 runs with matching data, code, sessions, and execution costs.</p>{jobs.filter(item => item.status === "completed").map(item => <label key={item.id}><input type="checkbox" checked={compareIds.includes(item.id)} onChange={e => { const current = compareIdsRef.current; const next = e.target.checked ? current.length < 4 ? [...current, item.id] : current : current.filter(id => id !== item.id); if (next === current) return; compareIdsRef.current = next; ++compareRequest.current; setComparing(false); setCompareIds(next); setComparison(null); }} /> Run #{item.id}</label>)}<button type="button" className="bt-refresh" disabled={compareIds.length < 2 || compareIds.length > 4 || comparing} onClick={() => void compareRuns()}>{comparing ? "Comparing…" : "Compare runs"}</button>{comparing && <span role="status" aria-live="polite">Comparing the selected runs…</span>}</div>}
        {operationError && <p role="alert" className="bt-error">{operationError}</p>}
        {refreshError && <p role="alert" className="bt-error">{refreshError}</p>}
        {comparison && <div className="bt-chart"><h4>Descriptive comparison</h4><p>Historical simulated results; this comparison does not establish profitability. Compared runs share the same persisted sessions.</p><div className="table-scroll" role="region" aria-label="Completed backtest comparison results" tabIndex={0}><table><caption>Performance metrics and settings for the selected completed backtest runs</caption><thead><tr><th scope="col">RUN / STRATEGY</th><th scope="col">Run-period strategy return (%)</th><th scope="col">CAGR (%/year; 252 sessions)</th><th scope="col">Annualized Sharpe (ratio)</th><th scope="col">Run-period max drawdown (%)</th><th scope="col">Run-period return vs SPY (pp)</th><th scope="col">STRATEGY / MODEL / ALLOCATION SETTINGS</th></tr></thead><tbody>{comparison.rows.map(row => <tr key={row.job_id}><td>#{row.job_id}<br />Strategy {row.strategy_id ?? "unavailable"} · version {row.strategy_version ?? "unavailable"}</td><td>{formatComparisonMetric(row.strategy.total_return, true)}</td><td>{formatComparisonMetric(row.strategy.annualized_return, true)}</td><td>{formatComparisonMetric(row.strategy.sharpe_ratio)}</td><td>{formatComparisonMetric(row.strategy.max_drawdown, true)}</td><td>{formatComparisonMetric(row.benchmark_relative_return, true, " pp")}</td><td><details><summary>View settings</summary><code>{JSON.stringify(Object.fromEntries(Object.entries(row.parameters).filter(([key]) => !["initial_cash", "participation_rate", "commission_bps", "slippage_bps"].includes(key))), null, 2)}</code></details></td></tr>)}</tbody></table></div></div>}
        {job && <><div className="bt-status"><strong>Run #{job.id} · {job.status}</strong><span>{job.strategy_id ? `Strategy ${job.strategy_id}` : "Strategy unavailable"} · version {job.strategy_version ?? "unavailable"}</span>{job.started_at && <span>Started {new Date(job.started_at).toLocaleString()}</span>}{job.status === "queued" && <span role="status" aria-live="polite">Backtest queued; waiting to start.</span>}{job.status === "running" && job.phase === "preparing" && <span role="status" aria-live="polite">Preparing market data and strategy inputs.</span>}{job.status === "running" && job.phase === "simulating" && (job.completed_sessions === null ? <span role="status" aria-live="polite">Simulation session progress is unavailable.</span> : <><span role="status" aria-live="polite">Simulating {job.completed_sessions} of {job.total_sessions ?? "…"} XNYS sessions.</span>{job.total_sessions != null && <progress aria-label="Simulation session progress" value={job.completed_sessions} max={job.total_sessions} />}</>)}{job.status === "running" && job.phase === "finalizing" && <span role="status" aria-live="polite">Finalizing results and saving the backtest.</span>}{job.status === "failed" && job.error && <p className="bt-error" role="alert">{safeMessage(job.error)}</p>}</div>
          {job.status === "completed" && !currentArtifact && artifactError?.jobId !== job.id && <p className="state" role="status" aria-live="polite">Loading saved backtest results…</p>}
          {job.status === "completed" && artifactError?.jobId === job.id && <p className="bt-error" role="alert">{artifactError.message} <button type="button" className="bt-refresh" onClick={() => { updateArtifactError(null); setArtifactRetry(current => current + 1); }}>Retry result</button></p>}
          {currentArtifact && <><div className="bt-job-head"><h3>Performance · {daily[0]?.session ?? "—"} to {daily[daily.length - 1]?.session ?? "—"} ({daily.length} XNYS sessions)</h3>{exportAvailable ? <a className="bt-export" href={`${(process.env.NEXT_PUBLIC_API_URL ?? "").replace(/\/$/, "")}/api/backtests/${job.id}/export`}>Download JSON</a> : <span className="bt-note" role="status">JSON export unavailable: redistribution permission is not affirmatively recorded for every data input.</span>}</div><div className="bt-metric-groups"><div><h4>Strategy</h4><MetricGrid values={currentArtifact.performance.strategy} /></div><div><h4>SPY benchmark (adjusted-close buy-and-hold)</h4><MetricGrid values={currentArtifact.performance.benchmark} /></div><div><h4>Relative to SPY</h4><MetricGrid values={{ benchmark_relative_return: currentArtifact.performance.benchmark_relative_return, tracking_error: currentArtifact.performance.tracking_error, information_ratio: currentArtifact.performance.information_ratio }} /></div></div>
            <p className="bt-note">Historical simulation using the recorded inputs below; these results are not forecasts or evidence of future performance. Opening-price fills are simulated approximations.</p>
            {(currentArtifact.manifest.data_origins?.includes("synthetic_generated") || currentArtifact.manifest.provider_labels?.includes("synthetic")) && <p className="bt-note">Synthetic / test input data; this run is not market-performance evidence.</p>}
            <details className="bt-chart"><summary>Run provenance and execution assumptions</summary><div className="table-scroll" role="region" aria-label="Backtest provenance and execution assumptions" tabIndex={0}><table><caption>Persisted provenance and execution assumptions for run #{job.id}</caption><thead><tr><th scope="col">FIELD</th><th scope="col">RECORDED VALUE</th></tr></thead><tbody>
              <tr><th scope="row">Strategy snapshot</th><td>Strategy {job.strategy_id ?? "unavailable"} · version {job.strategy_version ?? "unavailable"}</td></tr>
              <tr><th scope="row">Code revision</th><td>{currentArtifact.manifest.code_revision || "Unavailable"}</td></tr>
              <tr><th scope="row">Shared core version</th><td>{currentArtifact.manifest.shared_core_version || "Unavailable"}</td></tr>
              <tr><th scope="row">Input bars SHA-256</th><td>{currentArtifact.manifest.input_bars_sha256 || "Unavailable"}</td></tr>
              <tr><th scope="row">Provider labels</th><td>{recordedLabels(currentArtifact.manifest.provider_labels)}</td></tr>
              <tr><th scope="row">License labels</th><td>{recordedLabels(currentArtifact.manifest.license_labels)}</td></tr>
              <tr><th scope="row">Data origins</th><td>{recordedLabels(currentArtifact.manifest.data_origins)}</td></tr>
              <tr><th scope="row">Corporate-action status</th><td>{recordedLabels(currentArtifact.manifest.corporate_actions_statuses)}</td></tr>
              <tr><th scope="row">Initial cash</th><td>{recordedNumber(currentArtifact.manifest.parameters.initial_cash, value => `$${value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`)}</td></tr>
              <tr><th scope="row">Volume participation</th><td>{recordedNumber(currentArtifact.manifest.parameters.participation_rate, value => `${(value * 100).toFixed(2)}%`)}</td></tr>
              <tr><th scope="row">Commission</th><td>{recordedNumber(currentArtifact.manifest.parameters.commission_bps, value => `${value.toLocaleString()} bps`)}</td></tr>
              <tr><th scope="row">Slippage</th><td>{recordedNumber(currentArtifact.manifest.parameters.slippage_bps, value => `${value.toLocaleString()} bps`)}</td></tr>
              <tr><th scope="row">Model and strategy parameters</th><td><details><summary>View recorded settings</summary><code>{JSON.stringify(currentArtifact.manifest.parameters, null, 2)}</code></details></td></tr>
            </tbody></table></div></details>
            <div className="bt-chart"><h4>Equity and SPY benchmark</h4><div className="bt-legend"><span><i/>Portfolio</span><span><i className="benchmark-line"/>SPY benchmark</span></div><EquityChart portfolio={daily.map(({session,equity}) => ({session,equity}))} benchmark={currentArtifact.performance.benchmark_equity} /></div>
            <div className="bt-chart"><h4>Drawdown</h4><LineChart values={daily.map((point,index) => ({session:point.session,value:drawdown[index]}))} label="Portfolio drawdown from previous peak" color="#e58c83"/></div>
            <div className="bt-chart"><h4>Order outcomes <span>{fills.filter(row => row.fill.filled_quantity > 0).length} executed fills</span></h4>{fills.length ? <div className="table-scroll" role="region" aria-label="Backtest order outcomes" tabIndex={0}><table><caption>Executed, partially executed, and unfilled orders recorded for this backtest</caption><thead><tr><th scope="col">SESSION</th><th scope="col">SYMBOL</th><th scope="col">SIDE</th><th scope="col">REQUESTED SHARES</th><th scope="col">FILLED SHARES</th><th scope="col">UNFILLED SHARES</th><th scope="col">PRICE (USD/SHARE)</th><th scope="col">TOTAL TRANSACTION COST (USD)</th></tr></thead><tbody>{fills.map((row, i) => <tr key={`${row.fill.session}-${row.fill.symbol}-${i}`}><td>{row.fill.session}</td><td>{row.fill.symbol}</td><td>{row.fill.side}</td><td>{row.fill.requested_quantity.toFixed(4)}</td><td>{row.fill.filled_quantity.toFixed(4)}</td><td>{row.fill.unfilled_quantity.toFixed(4)}</td><td>{row.fill.fill_price?.toFixed(2) ?? "—"}</td><td>{row.fee.toFixed(2)}</td></tr>)}</tbody></table></div> : <div className="chart-empty">No fills in this run.</div>}</div>
          </>}
        </>}
      </section>
    </div>
  </section>;
}

function formatComparisonMetric(value: number | null | undefined, percent = false, unit = "%") {
  return typeof value === "number" && Number.isFinite(value) ? percent ? `${(value * 100).toFixed(2)}${unit}` : value.toFixed(3) : "—";
}
