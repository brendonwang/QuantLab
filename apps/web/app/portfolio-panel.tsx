"use client";

import { useEffect, useState } from "react";
import { api, BacktestArtifact, BacktestJob } from "./api-client";
import SectionHeading from "./section-heading";
import { endingShareState } from "./portfolio-holdings";
import { loadLatestPortfolioResult } from "./portfolio-result.mjs";

function money(value: number | undefined) {
  return value == null || !Number.isFinite(value) ? "Unavailable" : `$${value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function percent(value: number | null | undefined) {
  return value == null || !Number.isFinite(value) ? "Unavailable" : `${(value * 100).toFixed(2)}%`;
}

function exposureRows(exposure: Record<string, number> | null | undefined) {
  return exposure == null ? null : Object.entries(exposure).sort(([a], [b]) => a.localeCompare(b));
}

function allocationRows(
  weights: Record<string, number> | null | undefined,
  otherWeights?: Record<string, number>,
) {
  if (weights == null) return "Unavailable";
  const symbols = [...new Set([...Object.keys(weights), ...Object.keys(otherWeights ?? {})])].sort();
  return symbols.length
    ? symbols.map((symbol) => `${symbol}: ${percent(weights[symbol] ?? 0)}`).join(" · ")
    : "Cash only";
}

function grossTurnover(actual: Record<string, number> | undefined, target: Record<string, number>) {
  if (actual == null) return undefined;
  return [...new Set([...Object.keys(actual), ...Object.keys(target)])]
    .reduce((total, symbol) => total + Math.abs((target[symbol] ?? 0) - (actual[symbol] ?? 0)), 0);
}

export default function PortfolioPanel({ refreshKey }: { refreshKey: number }) {
  const [artifact, setArtifact] = useState<BacktestArtifact | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [latestFailure, setLatestFailure] = useState<BacktestJob | null>(null);
  const [failureLookupError, setFailureLookupError] = useState(false);
  const [latestJob, setLatestJob] = useState<{ refreshKey: number; id: number } | null>(null);
  const [retryKey, setRetryKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    setArtifact(null);
    setLatestFailure(null);
    setFailureLookupError(false);
    void api.listBacktests("failed").then(jobs => {
      if (!cancelled) setLatestFailure(jobs[0] ?? null);
    }).catch(() => {
      if (!cancelled) setFailureLookupError(true);
    });
    void loadLatestPortfolioResult(
      () => api.listBacktests("completed"),
      (id: number) => api.getBacktestResult(id),
      (id: number) => { if (!cancelled) setLatestJob({ refreshKey, id }); },
      latestJob?.refreshKey === refreshKey ? latestJob.id : null,
    ).then(result => {
      if (!cancelled && result) setArtifact(result);
    }).catch(() => {
      if (!cancelled) setError("Could not load the latest saved backtest result.");
    }).finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [refreshKey, retryKey]);

  const manifest = artifact?.manifest;
  const events = manifest?.events ?? [];
  const final = artifact?.result.daily.at(-1);
  const endingState = endingShareState(final?.positions);
  const cashPercent = final && Number.isFinite(final.cash) && Number.isFinite(final.equity) && final.equity !== 0 ? final.cash / final.equity * 100 : undefined;

  return <section className="portfolio-section" id="portfolio" aria-labelledby="portfolio-title">
    <SectionHeading index="06" title="Portfolio" titleId="portfolio-title" aside={<span className="count">HISTORICAL SIMULATION</span>} />
    <p className="portfolio-disclaimer">Historical simulation data from the latest completed backtest. These are not live holdings or current portfolio weights.</p>
    {latestFailure ? <p className="portfolio-muted" role="status">Latest failed backtest #{latestFailure.id}: {latestFailure.error ?? "No error detail available."}</p> : failureLookupError ? <p className="portfolio-muted" role="status">Failed backtest history is unavailable.</p> : null}
    {loading ? <div className="state" role="status" aria-live="polite">Loading persisted backtest…</div> : error ? <div className="state empty" role="alert">{error} <button type="button" className="market-button secondary" onClick={() => setRetryKey(value => value + 1)}>Retry</button></div> : !artifact ? <div className="state empty" role="status" aria-live="polite">No completed backtest results yet.</div> : <>
      <div className="portfolio-facts">
        <div><span>BACKTEST RUN</span><strong><code>{artifact.run_id}</code></strong></div>
        <div><span>FINAL SNAPSHOT DATE</span><strong>{final?.session ?? "Unavailable"}</strong></div>
        <div><span>FINAL SIMULATED TOTAL EQUITY</span><strong>{money(final?.equity)}</strong></div>
        <div><span>FINAL SIMULATED CASH</span><strong>{money(final?.cash)}{cashPercent == null || !Number.isFinite(cashPercent) ? " · Unavailable" : ` · ${cashPercent.toFixed(2)}% of equity`}</strong></div>
        <div><span>ALLOCATION METHOD</span><strong>{manifest?.parameters?.allocation_method ?? "Unavailable in artifact"}</strong></div>
      </div>
      <p className="portfolio-muted">Recorded inputs: providers {manifest?.provider_labels?.join(", ") || "Unavailable"}; license labels {manifest?.license_labels?.join(", ") || "Unavailable"}; corporate-action status {manifest?.corporate_actions_statuses?.join(", ") || "Unavailable"}. Input fingerprint <code title={manifest?.input_bars_sha256}>{manifest?.input_bars_sha256?.slice(0, 12) ?? "Unavailable"}</code>; code <code title={manifest?.code_revision}>{manifest?.code_revision?.slice(0, 12) ?? "Unavailable"}</code>; quantlab-core {manifest?.shared_core_version ?? "Unavailable"}. These labels and hashes record the artifact contents; they do not independently verify data rights or run provenance.</p>
      <div className="portfolio-columns">
        <section className="portfolio-detail" aria-label="Historical allocation history">
          <h3>Allocation history <span>Historical simulation</span></h3>
          {events.length ? <div className="table-scroll" role="region" aria-label="Allocation history table" tabIndex={0}><table><caption>Historical signal-close actual weights and next-session target weights; not current holdings</caption><thead><tr><th scope="col">Signal date</th><th scope="col">Execution date</th><th scope="col">Signal-close actual allocation</th><th scope="col">Signal-close cash</th><th scope="col">Next-session target allocation</th><th scope="col">Next-session target cash</th><th scope="col">Expected return (5 sessions)</th><th scope="col">Expected risk (5 sessions)</th><th scope="col">Gross turnover</th><th scope="col">Estimated cost</th><th scope="col">Actual sector exposure</th><th scope="col">Target sector exposure</th></tr></thead><tbody>{[...events].reverse().map((event) => {
            const diagnostics = event.optimizer_diagnostics;
            const actualSectors = exposureRows(diagnostics?.actual_sector_exposure);
            const targetSectors = exposureRows(diagnostics?.target_sector_exposure);
            const turnover = diagnostics?.turnover_fraction ?? grossTurnover(event.actual_weights, event.weights);
            const sectorText = (rows: [string, number][] | null) => rows == null ? "Unavailable" : rows.length ? rows.map(([sector, weight]) => `${sector}: ${percent(weight)}`).join(" · ") : "None";
            return <tr key={`${event.signal_session}-${event.execution_session}`}><td>{event.signal_session ?? "Unavailable"}</td><td>{event.execution_session ?? "Unavailable"}</td><td>{allocationRows(event.actual_weights, event.weights)}</td><td>{percent(event.actual_cash_weight)}</td><td>{allocationRows(event.weights, event.actual_weights)}</td><td>{percent(event.cash_weight)}</td><td>{diagnostics ? percent(diagnostics.expected_return_5d) : "Unavailable"}</td><td>{diagnostics ? percent(diagnostics.expected_risk_5d) : "Unavailable"}</td><td>{percent(turnover)}</td><td>{percent(diagnostics?.estimated_cost_fraction)}</td><td>{sectorText(actualSectors)}</td><td>{sectorText(targetSectors)}</td></tr>;
          })}</tbody></table></div> : <p className="portfolio-muted">No rebalance events were recorded in this artifact.</p>}
          <p className="portfolio-muted">Sector exposure reflects operator-supplied mappings used at each signal date; missing classifications are unavailable.</p>
          <p className="portfolio-muted">Configured constraints: {manifest?.parameters ? Object.entries(manifest.parameters).filter(([key]) => /constraint|sector|weight|turnover|risk|exposure/i.test(key)).map(([key, value]) => `${key}: ${typeof value === "string" ? value : JSON.stringify(value)}`).join(" · ") || "None recorded" : "Unavailable in artifact"}</p>
        </section>
        <section className="portfolio-detail" aria-label="Ending simulated share quantities">
          <h3>Ending share quantities <span>Final snapshot · historical simulation</span></h3>
          {endingState === "holdings" && final ? <div className="table-scroll" role="region" aria-label="Ending simulated share quantities table" tabIndex={0}><table><caption>Recorded ending quantities; per-symbol market values and current weights are unavailable</caption><thead><tr><th scope="col">Ticker</th><th scope="col">Shares</th></tr></thead><tbody>{Object.entries(final.positions).sort(([a], [b]) => a.localeCompare(b)).map(([symbol, quantity]) => <tr key={symbol}><td>{symbol}</td><td>{quantity.toLocaleString(undefined, { maximumFractionDigits: 6 })}</td></tr>)}</tbody></table></div> : <p className="portfolio-muted">{endingState === "all-cash" ? "No ending shares; the final simulated positions are all cash." : "Ending share quantities are unavailable."}</p>}
        </section>
      </div>
    </>}
  </section>;
}
