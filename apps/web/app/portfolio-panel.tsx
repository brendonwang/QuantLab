"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, BacktestArtifact, BacktestJob, PaperAccountReference, PaperTradingAccountDetail, SupervisedPaperTargetSnapshot } from "./api-client";
import SectionHeading from "./section-heading";
import { endingShareState, equityWeight, fetchPaperAccountDetail, fetchPaperAccountTarget, paperAllocationRows, preferredPaperAccountId } from "./portfolio-holdings";
import { loadLatestPortfolioResult } from "./portfolio-result.mjs";

const PAPER_ACCOUNT_PREFERENCE_KEY = "quantlab.portfolio.paper-account-id";

function storedPaperAccountId() {
  try {
    return window.localStorage.getItem(PAPER_ACCOUNT_PREFERENCE_KEY) ?? "";
  } catch {
    return "";
  }
}

function savePaperAccountId(accountId: string) {
  try {
    if (accountId) window.localStorage.setItem(PAPER_ACCOUNT_PREFERENCE_KEY, accountId);
    else window.localStorage.removeItem(PAPER_ACCOUNT_PREFERENCE_KEY);
  } catch { /* Storage is optional; account selection still works for this session. */ }
}

function money(value: number | undefined) {
  return value == null || !Number.isFinite(value) ? "Unavailable" : `$${value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function percent(value: number | null | undefined) {
  return value == null || !Number.isFinite(value) ? "Unavailable" : `${(value * 100).toFixed(2)}%`;
}

function quantity(value: number) {
  return Number.isFinite(value) ? value.toLocaleString(undefined, { maximumFractionDigits: 6 }) : "Unavailable";
}

function exposureRows(exposure: Record<string, number> | null | undefined) {
  return exposure == null ? null : Object.entries(exposure).sort(([a], [b]) => a.localeCompare(b));
}

function exposureText(exposure: Record<string, number> | null | undefined) {
  const rows = exposureRows(exposure);
  return rows == null ? "Unavailable" : rows.length ? rows.map(([sector, weight]) => `${sector}: ${percent(weight)}`).join(" · ") : "None";
}

function decimal(value: number | null | undefined) {
  return value == null || !Number.isFinite(value) ? "Unavailable" : value.toLocaleString(undefined, { maximumFractionDigits: 6 });
}

function optimizerConstraintText(
  inputs: NonNullable<SupervisedPaperTargetSnapshot["optimizer_inputs"]>,
  diagnostics: SupervisedPaperTargetSnapshot["optimizer_diagnostics"] | undefined,
) {
  const constraints = inputs.constraints;
  const symbolCaps = Object.entries(constraints.symbol_max_weights ?? {}).sort(([a], [b]) => a.localeCompare(b));
  const hasLiquidityInputs = constraints.average_daily_dollar_volume != null && constraints.portfolio_equity != null;
  const noLiquidityInputs = constraints.average_daily_dollar_volume == null && constraints.portfolio_equity == null;
  const liquidityConstraint = hasLiquidityInputs
    ? `Liquidity limit ${percent(constraints.participation_rate)} of 20-session ADV / equity`
    : noLiquidityInputs ? "No liquidity limit" : "Liquidity limit unavailable";
  const hasClassifications = constraints.sector_exposures != null
    && Object.keys(constraints.sector_exposures).length > 0
    && diagnostics?.sector_classifications != null
    && Object.keys(diagnostics.sector_classifications).length > 0;
  const noSectorCap = constraints.max_sector_exposure == null
    && constraints.sector_exposures == null
    && diagnostics?.sector_classifications == null;
  const sectorConstraint = noSectorCap
    ? "No sector cap"
    : constraints.max_sector_exposure != null && hasClassifications
      ? `Sector cap ${percent(constraints.max_sector_exposure)}`
      : "Sector cap unavailable";
  return [
    `Risk aversion λ ${decimal(inputs.risk_aversion)}`,
    `Maximum position ${percent(inputs.max_weight)}`,
    `Minimum cash ${percent(constraints.min_cash_weight)}`,
    `Turnover penalty ${decimal(constraints.turnover_penalty)}`,
    liquidityConstraint,
    sectorConstraint,
    symbolCaps.length ? `Symbol caps ${symbolCaps.map(([symbol, weight]) => `${symbol} ${percent(weight)}`).join(", ")}` : null,
  ].filter((value): value is string => value != null).join(" · ");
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
  const [paperAccounts, setPaperAccounts] = useState<PaperAccountReference[]>([]);
  const [paperAccountId, setPaperAccountId] = useState("");
  const [paperDetail, setPaperDetail] = useState<PaperTradingAccountDetail | null>(null);
  const [paperLoading, setPaperLoading] = useState(true);
  const [paperError, setPaperError] = useState(false);
  const [paperRetryKey, setPaperRetryKey] = useState(0);
  const [paperTarget, setPaperTarget] = useState<SupervisedPaperTargetSnapshot | null>(null);
  const [paperTargetLoading, setPaperTargetLoading] = useState(true);
  const [paperTargetError, setPaperTargetError] = useState(false);
  const paperAccountIdRef = useRef("");
  const paperListRequestId = useRef(0);
  const paperDetailRequestId = useRef(0);
  const paperTargetRequestId = useRef(0);

  const loadPaperTarget = useCallback(async (accountId: string) => {
    const requestId = ++paperTargetRequestId.current;
    setPaperTarget(null);
    setPaperTargetError(false);
    setPaperTargetLoading(Boolean(accountId));
    if (!accountId) return;
    try {
      const target = await fetchPaperAccountTarget(accountId, api.getPaperAccountTarget);
      if (requestId !== paperTargetRequestId.current) return;
      setPaperTarget(target);
    } catch {
      if (requestId === paperTargetRequestId.current) setPaperTargetError(true);
    } finally {
      if (requestId === paperTargetRequestId.current) setPaperTargetLoading(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    const requestId = ++paperListRequestId.current;
    ++paperDetailRequestId.current;
    ++paperTargetRequestId.current;
    setPaperLoading(true);
    setPaperError(false);
    setPaperDetail(null);
    setPaperTarget(null);
    setPaperTargetError(false);
    setPaperTargetLoading(true);

    void (async () => {
      let accounts: PaperAccountReference[];
      try {
        accounts = await api.listPaperAccountReferences();
      } catch {
        if (!cancelled && requestId === paperListRequestId.current) {
          setPaperAccounts([]);
          setPaperAccountId("");
          setPaperError(true);
          setPaperLoading(false);
          setPaperTargetLoading(false);
        }
        return;
      }
      if (cancelled || requestId !== paperListRequestId.current) return;
      const preferredId = paperAccountIdRef.current || storedPaperAccountId();
      const accountId = preferredPaperAccountId(accounts, preferredId);
      paperAccountIdRef.current = accountId;
      savePaperAccountId(accountId);
      setPaperAccounts(accounts);
      setPaperAccountId(accountId);
      if (!accountId) {
        setPaperLoading(false);
        setPaperTargetLoading(false);
        return;
      }

      void loadPaperTarget(accountId);
      const detailRequestId = ++paperDetailRequestId.current;
      try {
        const detail = await fetchPaperAccountDetail(accountId, api.getPaperTradingAccount);
        if (cancelled || detailRequestId !== paperDetailRequestId.current) return;
        setPaperDetail(detail);
      } catch {
        if (!cancelled && detailRequestId === paperDetailRequestId.current) setPaperError(true);
      } finally {
        if (!cancelled && detailRequestId === paperDetailRequestId.current) setPaperLoading(false);
      }
    })();

    return () => {
      cancelled = true;
      if (requestId === paperListRequestId.current) ++paperListRequestId.current;
      ++paperDetailRequestId.current;
      ++paperTargetRequestId.current;
    };
  }, [loadPaperTarget, refreshKey, paperRetryKey]);

  function selectPaperAccount(accountId: string) {
    paperAccountIdRef.current = accountId;
    savePaperAccountId(accountId);
    setPaperAccountId(accountId);
    setPaperDetail(null);
    setPaperError(false);
    void loadPaperTarget(accountId);
    const requestId = ++paperDetailRequestId.current;
    if (!accountId) {
      setPaperLoading(false);
      return;
    }
    setPaperLoading(true);
    void fetchPaperAccountDetail(accountId, api.getPaperTradingAccount).then(detail => {
      if (requestId !== paperDetailRequestId.current) return;
      setPaperDetail(detail);
    }).catch(() => {
      if (requestId === paperDetailRequestId.current) setPaperError(true);
    }).finally(() => {
      if (requestId === paperDetailRequestId.current) setPaperLoading(false);
    });
  }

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
  const paperRows = paperDetail
    ? paperAllocationRows(paperDetail.account.positions, paperDetail.account.cash_usd, paperDetail.account.equity_usd, paperTarget)
    : [];
  const targetDiagnostics = paperTarget?.optimizer_diagnostics;
  const targetOptimizerInputs = paperTarget?.optimizer_inputs;
  const targetCostModel = targetOptimizerInputs?.constraints.transaction_cost_model;

  return <section className="portfolio-section" id="portfolio" aria-labelledby="portfolio-title">
    <SectionHeading index="06" title="Portfolio" titleId="portfolio-title" aside={<span className="count">LOCAL PAPER + HISTORY</span>} />
    <section className="portfolio-detail portfolio-current" aria-labelledby="portfolio-paper-title" aria-busy={paperLoading}>
      <h3 id="portfolio-paper-title">Local paper account <span>LOCAL SIMULATED</span></h3>
      <p className="portfolio-muted">Use Refresh account after changes in Paper Trading to fetch a new snapshot. Position marks use the latest common stored close and may be stale. This is local simulated data, not broker or live account data.</p>
      <div className="portfolio-current-toolbar">
        <label htmlFor="portfolio-paper-account">Selected account</label>
        <select id="portfolio-paper-account" value={paperAccountId} disabled={paperLoading || !paperAccounts.length} onChange={event => selectPaperAccount(event.target.value)}>
          {paperAccounts.map(account => <option key={account.id} value={account.id}>{account.id}</option>)}
        </select>
        <button type="button" className="market-button secondary" disabled={paperLoading} onClick={() => setPaperRetryKey(value => value + 1)}>Refresh account</button>
      </div>
      {paperLoading ? <div className="state" role="status" aria-live="polite">Loading local simulated account…</div> : paperError ? <div className="state empty" role="alert">Local simulated account data is unavailable. <button type="button" className="market-button secondary" onClick={() => setPaperRetryKey(value => value + 1)}>Retry</button></div> : !paperAccounts.length ? <div className="state empty" role="status" aria-live="polite">No local simulated accounts yet. Create one in Paper Trading.</div> : paperDetail ? <>
        <div className="paper-state portfolio-mark-state" role="status">
          <span>Actual data status · {paperDetail.data_status === "available" ? "Available" : "Missing"}</span>
          <span>Actual data session · {paperDetail.data_session ?? (paperDetail.account.positions.length ? "Unavailable" : "Not applicable · cash-only account")}</span>
        </div>
        <div className="paper-metrics portfolio-current-metrics">
          <div><span>SELECTED ACCOUNT</span><strong>{paperDetail.account.id}</strong></div>
          <div><span>MARKED EQUITY</span><strong>{money(paperDetail.account.equity_usd)}</strong></div>
          <div><span>CASH</span><strong>{money(paperDetail.account.cash_usd)}</strong></div>
          <div><span>CASH ALLOCATION</span><strong>{percent(equityWeight(paperDetail.account.cash_usd, paperDetail.account.equity_usd))}</strong></div>
        </div>
        {paperAccounts.length > 0 && paperAccountId && <section className="portfolio-target" aria-labelledby="portfolio-target-title" aria-busy={paperTargetLoading}>
          <h4 id="portfolio-target-title">Supervised target allocation</h4>
          <p className="portfolio-muted">Target weights and optimizer diagnostics are signal-time estimates from a local simulated signal. They do not confirm that orders were accepted or filled.</p>
          {paperTargetLoading ? <p className="portfolio-muted" role="status" aria-live="polite">Loading target snapshot…</p> : paperTargetError ? <p className="portfolio-muted" role="alert">Target snapshot is unavailable. Refresh account to try again.</p> : !paperTarget ? <p className="portfolio-muted" role="status">No supervised target snapshot for this account yet.</p> : <>
            <div className="paper-state portfolio-mark-state" role="status">
              <span>Signal status · {paperTarget.status.toUpperCase()}</span>
              <span>Strategy · {paperTarget.strategy_name} · version {paperTarget.strategy_version}</span>
              <span>Target signal session · {paperTarget.signal_session}</span>
              <span>{paperTarget.is_stale ? "Previous supervised session snapshot · may not match the latest session." : "Snapshot belongs to the latest supervised session."}</span>
            </div>
            {paperTarget.rights_status === "synthetic_only_not_market_evidence" && <p className="portfolio-muted" role="status">Synthetic-only target · not market evidence.</p>}
            {(paperTarget.weights == null || paperTarget.cash_weight == null) && <p className="portfolio-muted">{paperTarget.status === "queued" ? "Target weights have not been calculated yet." : "Target weights are unavailable for this signal."}</p>}
            {(paperTarget.status === "blocked" || paperTarget.status === "failed") && <p className="portfolio-muted" role="status">Signal processing did not complete. See Paper Trading for session status.</p>}
            {targetDiagnostics ? <>
              <div className="paper-metrics portfolio-target-diagnostics">
                <div><span>EXPECTED RETURN (5 SESSIONS)</span><strong>{percent(targetDiagnostics.expected_return_5d)}</strong></div>
                <div><span>EXPECTED RISK (5 SESSIONS)</span><strong>{percent(targetDiagnostics.expected_risk_5d)}</strong></div>
                <div><span>GROSS TURNOVER</span><strong>{percent(targetDiagnostics.turnover_fraction)}</strong></div>
                <div><span>MODELED COST</span><strong>{percent(targetDiagnostics.estimated_cost_fraction)}</strong></div>
              </div>
              <p className="portfolio-muted">Expected risk is the unannualized standard deviation of five-session returns. Modeled cost is based on assumptions, not observed fills{targetCostModel ? ` · commission ${decimal(targetCostModel.commission_bps)} bps · slippage ${decimal(targetCostModel.slippage_bps)} bps` : ""}.</p>
              <p className="portfolio-muted">Actual sector exposure · {exposureText(targetDiagnostics.actual_sector_exposure)}</p>
              <p className="portfolio-muted">Target sector exposure · {exposureText(targetDiagnostics.target_sector_exposure)}</p>
            </> : <p className="portfolio-muted" role="status">{paperTarget.status === "queued" ? "Target calculation is queued; optimizer diagnostics are pending." : "Optimizer diagnostics are unavailable for this target."}</p>}
            {targetOptimizerInputs && <p className="portfolio-muted">Applied constraints · {optimizerConstraintText(targetOptimizerInputs, targetDiagnostics)}</p>}
            <p className="portfolio-muted">Sector exposure reflects operator-supplied mappings for the signal session; missing classifications are unavailable.</p>
          </>}
        </section>}
        <div className="table-scroll" role="region" aria-label="Actual and target allocation table" tabIndex={0}>
          <table><caption>Actual marks use the account data session; target weights use the separate signal session and do not show execution outcomes.</caption><thead><tr><th scope="col">Ticker</th><th scope="col">Actual shares</th><th scope="col">Actual value (USD)</th><th scope="col">Actual weight</th><th scope="col">Target weight</th></tr></thead><tbody>{paperRows.map(row => <tr key={row.symbol}><td>{row.symbol}</td><td>{row.shares == null ? "—" : quantity(row.shares)}</td><td>{money(row.actualValueUsd)}</td><td>{percent(row.actualWeight)}</td><td>{paperTargetLoading ? "Loading…" : percent(row.targetWeight)}</td></tr>)}</tbody></table>
        </div>
      </> : <div className="state empty" role="alert">Selected local simulated account data is unavailable.</div>}
    </section>
    <h3 className="portfolio-history-title">Historical backtest portfolio <span>HISTORICAL SIMULATION</span></h3>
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
            const turnover = diagnostics?.turnover_fraction ?? grossTurnover(event.actual_weights, event.weights);
            return <tr key={`${event.signal_session}-${event.execution_session}`}><td>{event.signal_session ?? "Unavailable"}</td><td>{event.execution_session ?? "Unavailable"}</td><td>{allocationRows(event.actual_weights, event.weights)}</td><td>{percent(event.actual_cash_weight)}</td><td>{allocationRows(event.weights, event.actual_weights)}</td><td>{percent(event.cash_weight)}</td><td>{diagnostics ? percent(diagnostics.expected_return_5d) : "Unavailable"}</td><td>{diagnostics ? percent(diagnostics.expected_risk_5d) : "Unavailable"}</td><td>{percent(turnover)}</td><td>{percent(diagnostics?.estimated_cost_fraction)}</td><td>{exposureText(diagnostics?.actual_sector_exposure)}</td><td>{exposureText(diagnostics?.target_sector_exposure)}</td></tr>;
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
