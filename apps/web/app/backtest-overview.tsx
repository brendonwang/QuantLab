"use client";

import { useEffect, useState } from "react";
import { api, BacktestArtifact, BacktestJob } from "./api-client";
import { EquityChart } from "./backtesting-panel";

function metric(value: number | null | undefined, percent = false) {
  if (value == null || !Number.isFinite(value)) return "Unavailable";
  return percent ? `${(value * 100).toFixed(2)}%` : value.toFixed(3);
}

export default function BacktestOverview() {
  const [jobs, setJobs] = useState<BacktestJob[]>([]);
  const [result, setResult] = useState<BacktestArtifact | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    setResult(null);
    api.listBacktests().then(async rows => {
      if (cancelled) return;
      setJobs(rows);
      const latestCompleted = rows.find(job => job.status === "completed");
      if (latestCompleted) {
        try {
          const artifact = await api.getBacktestResult(latestCompleted.id);
          if (!cancelled) setResult(artifact);
        } catch {
          if (!cancelled) setError("Could not load the saved result. Refresh to try again.");
        }
      }
    }).catch(() => {
      if (!cancelled) setError("Could not load saved backtests. Refresh to try again.");
    }).finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [refreshKey]);

  const lastEquity = result?.result.daily.at(-1)?.equity;
  const strategy = result?.performance.strategy;
  const benchmark = result?.performance.benchmark;
  return <>
    <div className="section-title"><div><span className="section-index">01</span><h2>Latest backtest</h2></div><span className="count">PERSISTED RESULTS</span></div>
    <section className="dashboard-panel" aria-label="Latest persisted backtest performance">
      <div className="equity-empty">
        {loading ? <><strong>Loading saved backtests…</strong><span>Reading persisted job and result records.</span></> : error ? <><strong>Backtest summary unavailable</strong><span role="alert">{error}</span></> : result ? <><strong>Latest completed backtest · run {result.run_id.slice(0, 10)}</strong><span>Final persisted equity ${lastEquity?.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }) ?? "Unavailable"}. This is a historical simulation, not a live portfolio.</span><a href="#backtesting">Open backtest workspace</a></> : <><strong>No completed backtest results yet</strong><span>Saved completed runs will appear here. This view does not represent a live portfolio.</span><a href="#backtesting">Run a backtest</a></>}
        <button className="overview-refresh" type="button" disabled={loading} onClick={() => setRefreshKey(value => value + 1)}>{loading ? "Refreshing…" : "Refresh"}</button>
      </div>
      {result && <div className="overview-equity-chart"><h3>Persisted equity curve <span>Historical simulation · not live portfolio data</span></h3><div className="bt-legend"><span><i/>Portfolio</span><span><i className="benchmark-line"/>SPY benchmark</span></div><EquityChart portfolio={result.result.daily} benchmark={result.performance.benchmark_equity} /></div>}
      <dl className="metrics-grid">
        {[
          ["Latest backtest equity", lastEquity == null ? "Unavailable" : `$${lastEquity.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`],
          ["Strategy return", metric(strategy?.total_return, true)],
          ["SPY benchmark return", metric(benchmark?.total_return, true)],
          ["Strategy annualized volatility", metric(strategy?.annualized_volatility, true)],
          ["Strategy Sharpe ratio", metric(strategy?.sharpe_ratio)],
          ["Strategy maximum drawdown", metric(strategy?.max_drawdown, true)],
          ["Benchmark maximum drawdown", metric(benchmark?.max_drawdown, true)],
        ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{loading ? "Loading…" : value}</dd></div>)}
      </dl>
    </section>

    <div className="section-title"><div><span className="section-index">02</span><h2>Activity</h2></div><span className="count">PERSISTED RECORDS</span></div>
    <section className="activity-grid" aria-label="Recent research and paper-trading activity">
      <div className="activity-item"><strong>Recent backtests</strong>{loading ? <span>Loading saved jobs…</span> : jobs.length ? <ul className="overview-job-list">{jobs.slice(0, 5).map(job => <li key={job.id}><a href="#backtesting">Run #{job.id}</a><span className={`job-status status-${job.status}`}>{job.status}</span></li>)}</ul> : <span>{error || "No saved backtests yet."}</span>}</div>
      <div className="activity-item"><strong>Model training</strong><span>Training history is not available yet.</span></div>
      <div className="activity-item"><strong>Active strategy</strong><span>Active selection is not available yet.</span></div>
      <div className="activity-item"><strong>Paper trading</strong><span>Paper-trading status is not available yet.</span></div>
      <div className="activity-item"><strong>Recent trades</strong><span>Paper-trading records are not available yet.</span></div>
      <div className="activity-item"><strong>Alerts</strong><span>Persisted alerts are not available yet.</span></div>
    </section>
  </>;
}
