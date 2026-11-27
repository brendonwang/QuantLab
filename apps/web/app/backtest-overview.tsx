"use client";

import { useEffect, useState } from "react";
import {
  ActiveModel,
  api,
  BacktestArtifact,
  BacktestJob,
  Experiment,
  ImportedTrainingResult,
  PaperTradingAccount,
  PaperTradingAccountDetail,
} from "./api-client";
import { EquityChart } from "./backtesting-panel";
import { dashboardAlertSummary, latestCompletedBacktest } from "./dashboard-backtest";
import type { DashboardAlert } from "./dashboard-backtest";
import SectionHeading from "./section-heading";

function metric(value: number | null | undefined, percent = false) {
  if (value == null || !Number.isFinite(value)) return "Unavailable";
  return percent ? `${(value * 100).toFixed(2)}%` : value.toFixed(3);
}

export default function BacktestOverview({ refreshKey }: { refreshKey: number }) {
  const [jobs, setJobs] = useState<BacktestJob[]>([]);
  const [latestCompletedJob, setLatestCompletedJob] = useState<BacktestJob | undefined>();
  const [completedBacktestsLoaded, setCompletedBacktestsLoaded] = useState(false);
  const [result, setResult] = useState<BacktestArtifact | null>(null);
  const [experiments, setExperiments] = useState<Experiment[] | null>(null);
  const [trainingResults, setTrainingResults] = useState<ImportedTrainingResult[] | null>(null);
  const [activeModels, setActiveModels] = useState<ActiveModel[] | null>(null);
  const [paperAccounts, setPaperAccounts] = useState<PaperTradingAccount[] | null>(null);
  const [paperAccount, setPaperAccount] = useState<PaperTradingAccountDetail | null>(null);
  const [paperAccountLoading, setPaperAccountLoading] = useState(false);
  const [alerts, setAlerts] = useState<DashboardAlert[] | null>(null);
  const [alertsIncomplete, setAlertsIncomplete] = useState(false);
  const [loading, setLoading] = useState(true);
  const [backtestHistoryLoading, setBacktestHistoryLoading] = useState(true);
  const [backtestHistoryError, setBacktestHistoryError] = useState("");
  const [completedBacktestsLoading, setCompletedBacktestsLoading] = useState(true);
  const [completedBacktestsError, setCompletedBacktestsError] = useState("");
  const [resultLoading, setResultLoading] = useState(false);
  const [resultError, setResultError] = useState("");
  const [activityError, setActivityError] = useState("");
  const [manualRefreshKey, setManualRefreshKey] = useState(0);
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setBacktestHistoryLoading(true);
    setBacktestHistoryError("");
    setCompletedBacktestsLoading(true);
    setCompletedBacktestsError("");
    setResultLoading(false);
    setResultError("");
    setActivityError("");
    setResult(null);
    setJobs([]);
    setLatestCompletedJob(undefined);
    setCompletedBacktestsLoaded(false);
    setExperiments(null);
    setTrainingResults(null);
    setActiveModels(null);
    setPaperAccounts(null);
    setPaperAccount(null);
    setPaperAccountLoading(false);
    setAlerts(null);
    setAlertsIncomplete(false);
    void api.listBacktests().then(rows => {
      if (!cancelled) setJobs(rows);
    }).catch(() => {
      if (!cancelled) setBacktestHistoryError("Could not load saved backtests. Refresh to try again.");
    }).finally(() => {
      if (!cancelled) setBacktestHistoryLoading(false);
    });
    void latestCompletedBacktest(api.listBacktests).then(latestCompleted => {
      if (cancelled) return;
      setLatestCompletedJob(latestCompleted);
      setCompletedBacktestsLoaded(true);
      if (latestCompleted) {
        setResultLoading(true);
        void api.getBacktestResult(latestCompleted.id).then(artifact => {
          if (!cancelled) setResult(artifact);
        }).catch(() => {
          if (!cancelled) setResultError("Could not load the saved result. Refresh to try again.");
        }).finally(() => {
          if (!cancelled) setResultLoading(false);
        });
      }
    }).catch(() => {
      if (!cancelled) {
        setCompletedBacktestsLoaded(false);
        setCompletedBacktestsError("Could not load completed backtests. Refresh to try again.");
      }
    }).finally(() => {
      if (!cancelled) setCompletedBacktestsLoading(false);
    });
    Promise.allSettled([
      api.listExperiments(),
      api.listTrainingResults(),
      api.listActiveModels(),
      api.listPaperTradingAccounts(),
      api.listBacktests("failed"),
    ]).then(([
      experimentRows,
      importedResults,
      models,
      accounts,
      failedBacktests,
    ]) => {
      if (cancelled) return;
      setExperiments(experimentRows.status === "fulfilled" ? experimentRows.value : null);
      setTrainingResults(importedResults.status === "fulfilled" ? importedResults.value : null);
      setActiveModels(models.status === "fulfilled" ? models.value : null);
      const alertSummary = dashboardAlertSummary(
        failedBacktests.status === "fulfilled" ? failedBacktests.value : null,
        experimentRows.status === "fulfilled" ? experimentRows.value : null,
      );
      setAlerts(alertSummary.alerts);
      setAlertsIncomplete(alertSummary.incomplete);
      if (accounts.status === "fulfilled") {
        setPaperAccounts(accounts.value);
        const account = accounts.value[0];
        if (account) {
          setPaperAccountLoading(true);
          void api.getPaperTradingAccount(account.id).then(detail => {
            if (!cancelled) setPaperAccount(detail);
          }).catch(() => {
            if (!cancelled) setPaperAccount(null);
          }).finally(() => {
            if (!cancelled) setPaperAccountLoading(false);
          });
        }
      } else {
        setPaperAccounts(null);
      }
    }).catch(() => {
      if (!cancelled) setActivityError("Could not load dashboard activity. Refresh to try again.");
    }).finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [refreshKey, manualRefreshKey]);

  const lastEquity = result?.result.daily.at(-1)?.equity;
  const daily = result?.result.daily;
  const firstSession = daily?.[0]?.session;
  const lastSession = daily?.at(-1)?.session;
  const persistedPeriod = firstSession && lastSession ? `${firstSession} to ${lastSession}` : "Unavailable";
  const usesSyntheticData = result?.manifest?.data_origins?.includes("synthetic_generated") || result?.manifest?.provider_labels?.includes("synthetic") || false;
  const strategy = result?.performance.strategy;
  const benchmark = result?.performance.benchmark;
  const recentFills = paperAccount?.orders.filter(order => order.filled_quantity > 0).slice(-3).reverse() ?? [];
  const backtestSummaryLoading = completedBacktestsLoading || resultLoading;
  return <>
    <SectionHeading index="01" title="Latest backtest" aside={<span className="count">PERSISTED RESULTS</span>} />
    <section className="dashboard-panel" aria-label="Latest persisted backtest performance" aria-busy={backtestSummaryLoading}>
      <div className="equity-empty">
        {backtestSummaryLoading ? <><strong role="status" aria-live="polite">Loading saved backtests…</strong><span>Reading persisted job and result records.</span></> : result ? <><strong role="status" aria-live="polite">Latest completed backtest · run {result.run_id.slice(0, 10)}</strong><span>Persisted sessions: {persistedPeriod}. Final persisted equity ${lastEquity?.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }) ?? "Unavailable"}. This is a historical simulation, not a live portfolio.</span>{usesSyntheticData && <span>Synthetic / test input data; this run is not market-performance evidence.</span>}<a href="#backtesting">Open backtest workspace</a></> : completedBacktestsError ? <><strong role="status" aria-live="polite">Backtest summary unavailable</strong><span role="alert">{completedBacktestsError}</span></> : resultError ? <><strong role="status" aria-live="polite">Backtest summary unavailable</strong><span role="alert">{resultError}</span></> : completedBacktestsLoaded ? <><strong role="status" aria-live="polite">No completed backtest results yet</strong><span>Saved completed runs will appear here. This view does not represent a live portfolio.</span><a href="#backtesting">Run a backtest</a></> : <><strong role="status" aria-live="polite">Loading saved backtests…</strong><span>Reading persisted job and result records.</span></>}
        <button className="overview-refresh" type="button" disabled={loading} onClick={() => setManualRefreshKey(value => value + 1)}>{loading ? "Refreshing…" : "Refresh"}</button>
      </div>
      {result && <div className="overview-equity-chart"><h3>Persisted equity curve <span>Historical simulation · not live portfolio data</span></h3><div className="bt-legend"><span><i/>Portfolio</span><span><i className="benchmark-line"/>SPY benchmark</span></div><EquityChart portfolio={result.result.daily} benchmark={result.performance.benchmark_equity} /></div>}
      <dl className="metrics-grid">
        {[
          ["Latest backtest equity", lastEquity == null ? "Unavailable" : `$${lastEquity.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`],
          ["Run-period strategy return", metric(strategy?.total_return, true)],
          ["Annualized strategy return (CAGR; 252 sessions/year)", metric(strategy?.annualized_return, true)],
          ["Run-period SPY benchmark return", metric(benchmark?.total_return, true)],
          ["Run-period return relative to SPY", metric(result?.performance.benchmark_relative_return, true)],
          ["Strategy annualized volatility (252 sessions/year)", metric(strategy?.annualized_volatility, true)],
          ["Annualized strategy Sharpe ratio (252 sessions/year)", metric(strategy?.sharpe_ratio)],
          ["Run-period strategy maximum drawdown", metric(strategy?.max_drawdown, true)],
          ["Run-period benchmark maximum drawdown", metric(benchmark?.max_drawdown, true)],
        ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{backtestSummaryLoading ? "Loading…" : value}</dd></div>)}
      </dl>
    </section>

    <SectionHeading index="02" title="Activity" aside={<span className="count">PERSISTED RECORDS</span>} />
    <section className="activity-grid" aria-label="Recent research and paper-trading activity" aria-busy={loading || backtestHistoryLoading || completedBacktestsLoading || paperAccountLoading}>
      {activityError && <span role="alert">{activityError}</span>}
      <div className="activity-item"><h3>Recent backtests</h3>{backtestHistoryLoading ? <span role="status" aria-live="polite">Loading saved jobs…</span> : backtestHistoryError ? <span role="alert">{backtestHistoryError}</span> : jobs.length ? <ul className="overview-job-list">{jobs.slice(0, 5).map(job => <li key={job.id}><a href="#backtesting">Run #{job.id}</a><span className={`job-status status-${job.status}`}>{job.status}</span></li>)}</ul> : <span>No saved backtests yet.</span>}</div>
      <div className="activity-item">
        <h3>Model-training history</h3>
        {loading ? <span>Loading training records…</span> : experiments === null && trainingResults === null ? <span>Training history unavailable.</span> : <>
          {experiments === null ? <span>Experiment history unavailable.</span> : experiments.length ? (
            <ul className="overview-job-list overview-training-history-list" aria-label="Recent model experiments">
              {experiments.slice(0, 5).map(experiment => <li key={experiment.id}>
                <span>Experiment #{experiment.id} · {experiment.model} / {experiment.target}</span>
                <span>{experiment.status} · {experiment.created_at.slice(0, 10)} · unverified</span>
              </li>)}
            </ul>
          ) : <span>No experiment runs recorded.</span>}
          {trainingResults === null ? <span>Imported results unavailable.</span> : trainingResults.length ? (
            <ul className="overview-job-list overview-training-history-list" aria-label="Recent imported training results">
              {trainingResults.slice(0, 5).map(result => <li key={result.artifact_id}>
                <span>Colab result · {result.job_id} · {result.model_type} / {result.target} · {result.validation_mse === null ? "validation MSE withheld by rights review" : `reported validation MSE ${result.validation_mse.toExponential(4)}`}</span>
                <span>{result.imported_at.slice(0, 10)} · unverified</span>
              </li>)}
            </ul>
          ) : <span>No Colab result imported.</span>}
        </>}
      </div>
      <div className="activity-item">
        <h3>Active inference models</h3>
        {loading ? <span>Loading model registry…</span> : activeModels === null ? <span>Model registry unavailable.</span> : activeModels.length ? <ul className="overview-job-list">{activeModels.map(model => <li key={model.target}><span>{model.target} · {model.model_type} · v{model.registry_version}</span><span>unverified</span></li>)}</ul> : <span>No model is active; activation is explicit.</span>}
      </div>
      <div className="activity-item">
        <h3>Strategy used</h3>
        {completedBacktestsLoading ? <span role="status" aria-live="polite">Loading saved backtests…</span> : completedBacktestsError ? <span role="alert">Completed backtest selection unavailable. {completedBacktestsError}</span> : !completedBacktestsLoaded ? <span>Completed backtest selection unavailable.</span> : !latestCompletedJob ? <span>Each backtest selects a saved strategy; there is no global active strategy.</span> : latestCompletedJob.strategy_id == null ? <span>Latest completed run has no linked strategy.</span> : <span>Run #{latestCompletedJob.id} used strategy #{latestCompletedJob.strategy_id}, version {latestCompletedJob.strategy_version ?? "unknown"}.</span>}
      </div>
      <div className="activity-item">
        <h3>Local paper account</h3>
        {loading ? <span>Loading simulated account…</span> : paperAccounts === null ? <span>Paper account status unavailable.</span> : paperAccounts.length === 0 ? <span>No local simulated account yet. Create one in Paper Trading.</span> : paperAccountLoading ? <span role="status" aria-live="polite">Loading account detail…</span> : !paperAccount ? <span>Account detail unavailable; review the Paper Trading page.</span> : <>
          <span>First listed account · {paperAccount.account.id} · change on <a href="#paper-trading">Paper Trading</a>.</span>
          <span>Equity ${paperAccount.account.equity_usd.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} · cash ${paperAccount.account.cash_usd.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} · {paperAccount.account.positions.length} positions</span>
          <span>{paperAccount.emergency_stop ? "Emergency stop active." : "Local simulation only; live orders are not supported."} Data · {paperAccount.data_status}</span>
        </>}
      </div>
      <div className="activity-item">
        <h3>Recent local paper fills</h3>
        {loading ? <span>Loading simulated fills…</span> : paperAccounts === null ? <span>Paper fill history unavailable.</span> : !paperAccounts.length ? <span>No local simulated account yet.</span> : paperAccountLoading ? <span role="status" aria-live="polite">Loading simulated fills…</span> : !paperAccount ? <span>Paper fill history unavailable.</span> : recentFills.length ? <ul className="overview-job-list" aria-label="Recent local simulated order fills">{recentFills.map(order => <li key={order.client_order_id}><span>{order.symbol} {order.side} · {order.filled_quantity.toLocaleString(undefined, { maximumFractionDigits: 6 })} @ {order.average_fill_price_usd == null ? "price unavailable" : `$${order.average_fill_price_usd.toFixed(2)}`}</span><span>{order.eligible_session ?? order.signal_session}</span></li>)}</ul> : <span>No local simulated fills recorded.</span>}
      </div>
      <div className="activity-item">
        <h3>Alerts</h3>
        {loading ? <span>Loading recent alerts…</span> : alerts === null ? (
          <span role="alert">Alerts unavailable. Refresh to try again.</span>
        ) : alerts.length ? (
          <>
            {alertsIncomplete && <span role="alert">Some alert sources could not be loaded; listed failures may be incomplete. Refresh to try again.</span>}
            <ul className="overview-job-list" aria-label="Recent backtest and experiment failures">
              {alerts.map(alert => <li key={alert.id}>
                <a href={alert.href}>{alert.label}</a>
                <time dateTime={alert.occurredAt}>{new Date(alert.occurredAt).toLocaleDateString()}</time>
              </li>)}
            </ul>
          </>
        ) : alertsIncomplete ? (
          <span role="alert">Some alert sources could not be loaded, so a complete failure summary is unavailable. Refresh to try again.</span>
        ) : <span>No recent backtest or model experiment failures.</span>}
      </div>
    </section>
  </>;
}
