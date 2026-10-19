"use client";

import { useEffect, useState } from "react";
import { api, BacktestArtifact } from "./api-client";
import SectionHeading from "./section-heading";
import { endingShareState } from "./portfolio-holdings";
import { loadLatestPortfolioResult } from "./portfolio-result.mjs";

function money(value: number | undefined) {
  return value == null || !Number.isFinite(value) ? "Unavailable" : `$${value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export default function PortfolioPanel({ refreshKey }: { refreshKey: number }) {
  const [artifact, setArtifact] = useState<BacktestArtifact | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [latestJob, setLatestJob] = useState<{ refreshKey: number; id: number } | null>(null);
  const [retryKey, setRetryKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    setArtifact(null);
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
  const cashPercent = final && final.equity !== 0 ? final.cash / final.equity * 100 : undefined;

  return <section className="portfolio-section" id="portfolio" aria-labelledby="portfolio-title">
    <SectionHeading index="06" title="Portfolio" titleId="portfolio-title" aside={<span className="count">HISTORICAL SIMULATION</span>} />
    <p className="portfolio-disclaimer">Historical simulation data from the latest completed backtest. These are not live holdings or current portfolio weights.</p>
    {loading ? <div className="state" role="status" aria-live="polite">Loading persisted backtest…</div> : error ? <div className="state empty" role="alert">{error} <button type="button" className="market-button secondary" onClick={() => setRetryKey(value => value + 1)}>Retry</button></div> : !artifact ? <div className="state empty" role="status" aria-live="polite">No completed backtest results yet.</div> : <>
      <div className="portfolio-facts">
        <div><span>BACKTEST RUN</span><strong><code>{artifact.run_id}</code></strong></div>
        <div><span>FINAL SNAPSHOT DATE</span><strong>{final?.session ?? "Unavailable"}</strong></div>
        <div><span>FINAL SIMULATED TOTAL EQUITY</span><strong>{money(final?.equity)}</strong></div>
        <div><span>FINAL SIMULATED CASH</span><strong>{money(final?.cash)}{cashPercent == null ? " · Unavailable" : ` · ${cashPercent.toFixed(2)}% of equity`}</strong></div>
        <div><span>ALLOCATION METHOD</span><strong>{manifest?.parameters?.allocation_method ?? "Unavailable in artifact"}</strong></div>
      </div>
      <p className="portfolio-muted">Recorded inputs: providers {manifest?.provider_labels?.join(", ") || "Unavailable"}; license labels {manifest?.license_labels?.join(", ") || "Unavailable"}; corporate-action status {manifest?.corporate_actions_statuses?.join(", ") || "Unavailable"}. Input fingerprint <code title={manifest?.input_bars_sha256}>{manifest?.input_bars_sha256?.slice(0, 12) ?? "Unavailable"}</code>; code <code title={manifest?.code_revision}>{manifest?.code_revision?.slice(0, 12) ?? "Unavailable"}</code>; quantlab-core {manifest?.shared_core_version ?? "Unavailable"}. These labels and hashes record the artifact contents; they do not independently verify data rights or run provenance.</p>
      <div className="portfolio-columns">
        <section className="portfolio-detail" aria-label="Historical allocation history">
          <h3>Allocation history <span>Historical simulation</span></h3>
          {events.length ? <div className="table-scroll" role="region" aria-label="Allocation history table" tabIndex={0}><table><caption>Historical target weights; not current weights</caption><thead><tr><th scope="col">Signal date</th><th scope="col">Execution date</th><th scope="col">Cash target</th><th scope="col">Ticker</th><th scope="col">Target weight</th></tr></thead><tbody>{[...events].reverse().flatMap((event) => {
            const targets: [string, number | undefined][] = Object.entries(event.weights ?? {}).sort(([a], [b]) => a.localeCompare(b));
            if (!targets.length) targets.push(["Cash only", undefined]);
            return targets.map(([symbol, weight]) => <tr key={`${event.signal_session}-${event.execution_session}-${symbol}`}><td>{event.signal_session ?? "Unavailable"}</td><td>{event.execution_session ?? "Unavailable"}</td><td>{event.cash_weight == null ? "Unavailable" : `${(event.cash_weight * 100).toFixed(2)}%`}</td><td>{symbol}</td><td>{weight == null ? "—" : `${(weight * 100).toFixed(2)}%`}</td></tr>);
          })}</tbody></table></div> : <p className="portfolio-muted">No rebalance events were recorded in this artifact.</p>}
        </section>
        <section className="portfolio-detail" aria-label="Ending simulated share quantities">
          <h3>Ending share quantities <span>Final snapshot · historical simulation</span></h3>
          {endingState === "holdings" && final ? <div className="table-scroll" role="region" aria-label="Ending simulated share quantities table" tabIndex={0}><table><caption>Recorded ending quantities; per-symbol market values and current weights are unavailable</caption><thead><tr><th scope="col">Ticker</th><th scope="col">Shares</th></tr></thead><tbody>{Object.entries(final.positions).sort(([a], [b]) => a.localeCompare(b)).map(([symbol, quantity]) => <tr key={symbol}><td>{symbol}</td><td>{quantity.toLocaleString(undefined, { maximumFractionDigits: 6 })}</td></tr>)}</tbody></table></div> : <p className="portfolio-muted">{endingState === "all-cash" ? "No ending shares; the final simulated positions are all cash." : "Ending share quantities are unavailable."}</p>}
        </section>
      </div>
    </>}
  </section>;
}
