"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import { api, AlpacaMarketDataFeed, BackgroundJobStatus, DailyBar, HistoricalDataProvider, MarketDataIngestion, MarketDataQuality, RightsReview, StoredInstrument, Strategy } from "./api-client";
import { clearPendingIngestion, readPendingIngestion, savePendingIngestion } from "./market-data-pending.mjs";
import { waitForIngestion } from "./market-data-polling.mjs";
import { operatorRightsReviewCoverage } from "./market-data-provenance.mjs";
import { marketDataErrorMessage } from "./market-data-errors.mjs";
import styles from "./market-data-panel.module.css";
import SectionHeading from "./section-heading";

type PendingIngestion = { id: number; symbol: string; start: string; end: string };

const INGESTION_WAIT_WINDOW_MS = 60_000;
const INGESTION_POLL_INTERVAL_MS = 1_000;
const INGESTION_STATUS_REQUEST_TIMEOUT_MS = 15_000;
const INGESTION_RECOVERY_WARNING = "Browser storage could not save this job's recovery state; keep this page open to check status.";

function localDate(date: Date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

function dataOrigin(bar: DailyBar) {
  if (bar.data_origin === "operator_csv") return "Operator-supplied CSV (unverified)";
  if (bar.data_origin === "provider_api") return "Provider API path (source and rights not independently validated)";
  if (bar.data_origin === "synthetic_generated") return "Synthetic / test data";
  return "Origin unspecified";
}

function rightsValue(value: boolean | undefined) {
  if (value === true) return "yes in operator review (unverified)";
  if (value === false) return "no in operator review (unverified)";
  return "unknown (not recorded)";
}

function rightsReviewSummary(review: RightsReview) {
  const scopes = [
    `local retention: ${rightsValue(review.local_retention_allowed)}`,
    `derived artifacts: ${rightsValue(review.derived_artifacts_allowed)}`,
    `cloud processing: ${rightsValue(review.cloud_processing_allowed)}`,
  ];
  if (review.rights_review_version === 2) {
    scopes.push(
      `personal research: ${rightsValue(review.personal_research_allowed)}`,
      `local visualization: ${rightsValue(review.local_visualization_allowed)}`,
      `redistribution: ${rightsValue(review.redistribution_allowed)}`,
    );
  } else if (review.rights_review_version === undefined) {
    scopes.push(
      "legacy rights review v1 is incomplete: personal research, local visualization, and redistribution were not recorded and remain unknown",
    );
  } else {
    scopes.push("unrecognized rights review version; personal research, local visualization, and redistribution remain unknown");
  }
  return scopes.join(" · ");
}

function priceChart(bars: DailyBar[]) {
  if (!bars.length) return null;
  const width = 760;
  const plotLeft = 64;
  const volumeBottom = 292;
  const values = bars.flatMap((bar) => [bar.low, bar.high]);
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const maxVolume = Math.max(...bars.map((bar) => bar.volume), 1);
  const step = (width - plotLeft) / bars.length;
  const y = (value: number) => 18 + ((max - value) / span) * 194;
  return (
    <svg className="ohlcv-chart" viewBox={`0 0 ${width} 310`} role="img" aria-label={`Daily OHLC and volume for ${bars[0].symbol}`}>
      {[0, 1, 2, 3].map((line) => {
        const lineY = 18 + (194 * line) / 3;
        const value = max - (span * line) / 3;
        return <g key={line}><line x1={plotLeft} x2={width} y1={lineY} y2={lineY} className="chart-grid" /><text x="4" y={lineY - 4} className="chart-label">{value.toFixed(2)}</text></g>;
      })}
      <line x1={plotLeft} x2={width} y1="245" y2="245" className="chart-grid" />
      {bars.map((bar, index) => {
        const x = plotLeft + (index + 0.5) * step;
        const rising = bar.close >= bar.open;
        const top = y(Math.max(bar.open, bar.close));
        const bodyHeight = Math.max(1, Math.abs(y(bar.open) - y(bar.close)));
        const bodyWidth = Math.max(1, Math.min(8, step * 0.62));
        const volumeHeight = (bar.volume / maxVolume) * 38;
        return <g key={bar.session}>
          <title>{`${bar.session} O ${bar.open} H ${bar.high} L ${bar.low} C ${bar.close} (price currency unspecified) V ${bar.volume} shares`}</title>
          <line x1={x} x2={x} y1={y(bar.high)} y2={y(bar.low)} className={rising ? "candle-up" : "candle-down"} />
          <rect x={x - bodyWidth / 2} y={top} width={bodyWidth} height={bodyHeight} className={rising ? "candle-up" : "candle-down"} />
          <rect x={x - Math.max(1, step * 0.32)} y={volumeBottom - volumeHeight} width={Math.max(2, step * 0.64)} height={volumeHeight} className={rising ? "volume-up" : "volume-down"} />
        </g>;
      })}
      <text x="4" y="258" className="chart-label">VOLUME (SHARES)</text>
      <text x="4" y="304" className="chart-label">{bars[0].session}</text>
      {bars.length > 1 && <text x={width - 4} y="304" textAnchor="end" className="chart-label">{bars[bars.length - 1].session}</text>}
    </svg>
  );
}

export default function MarketDataPanel({ onDemoCreated }: { onDemoCreated: (strategy: Strategy, start: string, end: string) => void }) {
  const today = new Date();
  const yearAgo = new Date(today);
  yearAgo.setFullYear(yearAgo.getFullYear() - 1);
  const yesterday = new Date(today);
  yesterday.setUTCDate(yesterday.getUTCDate() - 1);
  const [symbol, setSymbol] = useState("QQQ");
  const [start, setStart] = useState(localDate(yearAgo));
  const [end, setEnd] = useState(yesterday.toISOString().slice(0, 10));
  const [provider, setProvider] = useState<HistoricalDataProvider>("alpaca");
  const [bars, setBars] = useState<DailyBar[] | null>(null);
  const [quality, setQuality] = useState<MarketDataQuality | null>(null);
  const [error, setError] = useState("");
  const [qualityError, setQualityError] = useState("");
  const [busy, setBusy] = useState<"read" | "ingest" | "demo" | "import" | "">("");
  const [ingestionStatus, setIngestionStatus] = useState("");
  const [pendingIngestion, setPendingIngestion] = useState<PendingIngestion | null>(null);
  const [pendingRecoverySaved, setPendingRecoverySaved] = useState(true);
  const [refreshExisting, setRefreshExisting] = useState(false);
  const [csvFile, setCsvFile] = useState<File | null>(null);
  const [csvProvider, setCsvProvider] = useState<HistoricalDataProvider>("alpaca");
  const [csvLicense, setCsvLicense] = useState("");
  const [csvFeed, setCsvFeed] = useState<AlpacaMarketDataFeed>("iex");
  const [instrumentQuery, setInstrumentQuery] = useState("");
  const [storedInstruments, setStoredInstruments] = useState<StoredInstrument[]>([]);
  const [searchError, setSearchError] = useState("");
  const [didSearch, setDidSearch] = useState(false);
  const storedSearchId = useRef(0);

  useEffect(() => {
    const pending = readPendingIngestion();
    if (pending) {
      setPendingIngestion(pending);
      setIngestionStatus(
        `Market data job #${pending.id} is waiting for a status check after reload.`,
      );
    }
  }, []);

  function clearLoadedData() {
    setBars(null);
    setQuality(null);
    setError("");
    setQualityError("");
  }

  function clearSelectedHistory() {
    clearLoadedData();
    if (!pendingIngestion) setIngestionStatus("");
  }

  async function searchStored(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const searchId = ++storedSearchId.current;
    if (!instrumentQuery.trim() || instrumentQuery.trim().length > 16) {
      setStoredInstruments([]);
      setDidSearch(false);
      setSearchError("Enter a search of 1–16 characters.");
      return;
    }
    setSearchError("");
    setStoredInstruments([]);
    setDidSearch(false);
    try {
      const results = await api.searchStoredInstruments(instrumentQuery.trim());
      if (searchId === storedSearchId.current) {
        setStoredInstruments(results);
        setDidSearch(true);
      }
    } catch (err) {
      if (searchId === storedSearchId.current) {
        setStoredInstruments([]);
        setSearchError(marketDataErrorMessage(err, "Could not search stored instruments."));
      }
    }
  }

  async function loadStoredData(query: Pick<PendingIngestion, "symbol" | "start" | "end">) {
    const retrieved = await api.getMarketData(query.symbol, query.start, query.end);
    setBars(retrieved);
    setQuality(null);
    try {
      setQuality(await api.getMarketDataQuality(query.symbol, query.start, query.end));
    } catch (err) {
      setQualityError(marketDataErrorMessage(err, "Could not load the data quality report."));
    }
  }

  async function pollIngestion(pending: PendingIngestion, recoverySaved = true): Promise<MarketDataIngestion | null> {
    let latestStatus: BackgroundJobStatus = "queued";
    const recoveryWarning = recoverySaved ? "" : ` ${INGESTION_RECOVERY_WARNING}`;
    const job = await waitForIngestion(
      pending.id,
      async (id) => {
        const controller = new AbortController();
        const timeout = window.setTimeout(
          () => controller.abort(),
          INGESTION_STATUS_REQUEST_TIMEOUT_MS,
        );
        try {
          return await api.getMarketDataIngestion(id, controller.signal);
        } finally {
          window.clearTimeout(timeout);
        }
      },
      (status) => {
        latestStatus = status;
        setIngestionStatus(`Market data job #${pending.id} is ${status}.${recoveryWarning}`);
      },
      {
        timeoutMs: INGESTION_WAIT_WINDOW_MS,
        pollIntervalMs: INGESTION_POLL_INTERVAL_MS,
      },
    );
    if (!job) {
      setIngestionStatus(
        `Market data job #${pending.id} is still ${latestStatus}. Waiting stopped after 60 seconds; check its status to continue.${recoveryWarning}`,
      );
    }
    return job;
  }

  async function load(ingest: boolean) {
    if (!symbol.trim() || !start || !end || start > end) {
      setError("Enter a symbol and a valid date range.");
      return;
    }
    const query = { symbol: symbol.trim(), start, end };
    let activeIngestion: PendingIngestion | null = null;
    let ingestionResolved = false;
    let recoverySaved = true;
    setBusy(ingest ? "ingest" : "read");
    clearLoadedData();
    if (ingest || !pendingIngestion) setIngestionStatus("");
    try {
      if (ingest) {
        const submitted = await api.ingestMarketData(
          query.symbol,
          query.start,
          query.end,
          refreshExisting,
          provider,
        );
        activeIngestion = { id: submitted.id, ...query };
        recoverySaved = savePendingIngestion(activeIngestion);
        setPendingRecoverySaved(recoverySaved);
        setPendingIngestion(activeIngestion);
        if (!recoverySaved) setIngestionStatus(INGESTION_RECOVERY_WARNING);
        const job = await pollIngestion(activeIngestion, recoverySaved);
        if (!job) return;
        ingestionResolved = true;
        clearPendingIngestion(activeIngestion.id);
        setPendingIngestion(null);
        setPendingRecoverySaved(true);
        if (job.status === "failed") throw new Error(job.error || "Market data download failed.");
        setIngestionStatus("");
      }
      await loadStoredData(query);
    } catch (err) {
      setError(marketDataErrorMessage(err, "Market data request failed."));
      if (activeIngestion && !ingestionResolved) {
        setIngestionStatus(
          `Could not confirm the status of market data job #${activeIngestion.id}. It may still be active; check its status to continue.${recoverySaved ? "" : ` ${INGESTION_RECOVERY_WARNING}`}`,
        );
      } else if (!pendingIngestion) {
        setIngestionStatus("");
      }
    } finally {
      setBusy("");
    }
  }

  async function checkPendingIngestion() {
    if (!pendingIngestion) return;
    const pending = pendingIngestion;
    const recoverySaved = pendingRecoverySaved;
    let ingestionResolved = false;
    setBusy("ingest");
    clearLoadedData();
    try {
      const job = await pollIngestion(pending, recoverySaved);
      if (!job) return;
      ingestionResolved = true;
      clearPendingIngestion(pending.id);
      setPendingIngestion(null);
      setPendingRecoverySaved(true);
      if (job.status === "failed") throw new Error(job.error || "Market data download failed.");
      setIngestionStatus("");
      if (symbol.trim() === pending.symbol && start === pending.start && end === pending.end) {
        await loadStoredData(pending);
      } else {
        setIngestionStatus(
          `Market data job #${pending.id} completed for ${pending.symbol} (${pending.start} to ${pending.end}). Retrieve history to load the current selection.`,
        );
      }
    } catch (err) {
      setError(marketDataErrorMessage(err, "Market data status request failed."));
      if (!ingestionResolved) {
        setIngestionStatus(
          `Could not confirm the status of market data job #${pending.id}. It may still be active; check its status to retry.${recoverySaved ? "" : ` ${INGESTION_RECOVERY_WARNING}`}`,
        );
      } else {
        setIngestionStatus("");
      }
    } finally {
      setBusy("");
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void load(false);
  }

  async function importCsv(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!symbol.trim() || !start || !end || start > end) {
      setError("Enter a symbol and a valid date range.");
      return;
    }
    if (!csvFile || !csvLicense.trim()) {
      setError("Choose a CSV file and enter the plan-tier label from its configured provider review.");
      return;
    }
    const query = { symbol: symbol.trim(), start, end };
    setBusy("import");
    clearLoadedData();
    setIngestionStatus("");
    try {
      const imported = await api.importMarketDataCsv(
        query.symbol,
        query.start,
        query.end,
        csvProvider,
        csvLicense.trim(),
        csvFile,
        csvProvider === "alpaca" ? csvFeed : undefined,
      );
      setIngestionStatus(
        `Imported ${imported.row_count} bars for ${imported.symbol} (${imported.start} to ${imported.end}) using the configured ${imported.provider} review. The attached review is an operator attestation, not independent proof of provider rights.`,
      );
      try {
        await loadStoredData(query);
      } catch (err) {
        setError(
          `The CSV was imported, but stored market data could not be refreshed: ${marketDataErrorMessage(err, "request failed")}`,
        );
      }
    } catch (err) {
      setError(marketDataErrorMessage(err, "Could not import the market-data CSV."));
    } finally {
      setBusy("");
    }
  }

  async function loadDemo() {
    if (!symbol.trim() || !start || !end || start > end) {
      setError("Enter a symbol and a valid date range.");
      return;
    }
    setBusy("demo"); clearLoadedData(); setIngestionStatus("");
    try {
      const demo = await api.createSyntheticDemo(symbol.trim(), start, end);
      setIngestionStatus(`Generated ${demo.row_count} synthetic bars. This is not real market history.`);
      onDemoCreated(demo.strategy, start, end);
      try {
        setBars(await api.getMarketData(symbol.trim(), start, end));
        try {
          setQuality(await api.getMarketDataQuality(symbol.trim(), start, end));
        } catch (err) {
          setQualityError(marketDataErrorMessage(err, "Could not load the data quality report."));
        }
      } catch (err) {
        setError(`Demo and strategy were saved, but market data could not be refreshed: ${marketDataErrorMessage(err, "request failed")}`);
      }
    } catch (err) {
      setError(marketDataErrorMessage(err, "Could not create the synthetic demo."));
    } finally { setBusy(""); }
  }

  const providers = bars ? [...new Set(bars.map((bar) => `${bar.provider || "Unspecified provider"} / ${bar.license || "license unspecified"}`))] : [];
  const rightsReviews = new Map<string, RightsReview>();
  for (const bar of bars ?? []) {
    if (bar.operator_rights_attestation) {
      rightsReviews.set(JSON.stringify(bar.operator_rights_attestation), bar.operator_rights_attestation);
    }
  }
  const reviewCoverage = operatorRightsReviewCoverage(bars ?? []);
  const actions = bars?.filter((bar) => bar.dividend_cash !== 0 || bar.split_factor !== 1) ?? [];
  const actionEvents = bars?.flatMap((bar) => bar.corporate_action_events) ?? [];
  const coverage = bars?.length ? `${bars[0].session} – ${bars[bars.length - 1].session} · ${bars.length} returned sessions` : bars ? "No records returned" : "Not loaded";

  return <section id="market-data" className="market-data-section">
    <SectionHeading index="04" title="Market Data" aside={<span className="count">PERSISTED DAILY BARS</span>} />
    <section className="market-panel" aria-label="Market data lookup">
      <div className={styles.workflows}>
        <section className={styles.workflow} aria-labelledby="market-retrieval-title">
          <h3 id="market-retrieval-title" className={styles.workflowTitle}>Retrieve or update history</h3>
      <form className="market-controls" onSubmit={submit}>
        <label>INSTRUMENT SYMBOL<input aria-label="Instrument symbol" value={symbol} onChange={(event) => { clearSelectedHistory(); setSymbol(event.target.value); }} maxLength={16} autoCapitalize="characters" placeholder="SPY" required disabled={!!busy} /></label>
        <label>FROM<input aria-label="Start date" type="date" value={start} onChange={(event) => { clearSelectedHistory(); setStart(event.target.value); }} required disabled={!!busy} /></label>
        <label>TO<input aria-label="End date" type="date" value={end} onChange={(event) => { clearSelectedHistory(); setEnd(event.target.value); }} required disabled={!!busy} /></label>
        <label>DOWNLOAD PROVIDER<select aria-label="Historical data provider" value={provider} onChange={(event) => { const next = event.target.value as HistoricalDataProvider; setProvider(next); if (next === "alpaca") setRefreshExisting(false); }} disabled={!!busy}><option value="alpaca">Alpaca</option><option value="tiingo">Tiingo</option></select></label>
        <button className="market-button secondary" type="submit" disabled={!!busy}>{busy === "read" ? "Loading…" : "Retrieve history"}</button>
        <button className="market-button" type="button" disabled={!!busy || !!pendingIngestion} onClick={() => void load(true)}>{busy === "ingest" ? "Updating…" : pendingIngestion ? `Job #${pendingIngestion.id} active` : "Download / update"}</button>
        <button className="market-button secondary" type="button" disabled={!!busy || !!pendingIngestion} onClick={() => void loadDemo()}>{busy === "demo" ? "Generating…" : "Create synthetic demo"}</button>
        <label className="market-refresh-option"><input type="checkbox" aria-label="Refresh the full selected date range" checked={refreshExisting} disabled={!!busy || provider === "alpaca"} onChange={(event) => setRefreshExisting(event.target.checked)} />{provider === "alpaca" ? "Alpaca always refetches the selected raw-bar range and action snapshot; slower and more API requests." : "Re-fetch the full selected range to check for older bar or action corrections; slower."}</label>
      </form>
          <p className="market-help">Enter a ticker symbol and date range. Retrieval reads locally persisted records; download/update requests the selected provider only when pressed, after its current rights review and credentials pass the local gate. Alpaca returns raw bars with an unverified corporate-action snapshot; an empty snapshot does not confirm that no actions occurred. A rights review is an operator attestation, not proof of provider permissions; derived artifacts and Colab processing need separate affirmative review. {provider === "alpaca" ? "Each Alpaca download/update re-fetches raw bars for the full selected range and the all-date corporate-action snapshot; this may be slower and use more API requests." : "By default, Tiingo download/update fetches missing sessions and overlaps the latest one; enable full-range refresh to check older bars and action corrections."} Create synthetic demo generates clearly labeled local-only bars and a baseline momentum strategy.</p>
        </section>
        <section className={styles.workflow} aria-labelledby="market-csv-title">
          <h3 id="market-csv-title" className={styles.workflowTitle}>Import a local CSV</h3>
      <form className="market-controls" onSubmit={importCsv}>
        <label>DAILY BARS CSV<input aria-label="Daily market data CSV" type="file" accept=".csv,text/csv" required disabled={!!busy} onChange={(event) => setCsvFile(event.target.files?.[0] ?? null)} /></label>
        <label>CSV PROVIDER<select aria-label="CSV provider" value={csvProvider} onChange={(event) => { setCsvProvider(event.target.value as HistoricalDataProvider); setCsvLicense(""); }} required disabled={!!busy}><option value="tiingo">Tiingo</option><option value="alpaca">Alpaca</option></select></label>
        <label>PLAN TIER LABEL<input aria-label="CSV license label" value={csvLicense} onChange={(event) => setCsvLicense(event.target.value)} maxLength={512} placeholder="Must match the configured review" required disabled={!!busy} /></label>
        {csvProvider === "alpaca" && <label>ALPACA FEED<select aria-label="Alpaca CSV feed" value={csvFeed} onChange={(event) => { setCsvFeed(event.target.value as AlpacaMarketDataFeed); setCsvLicense(""); }} required disabled={!!busy}><option value="iex">IEX</option><option value="otc">OTC</option><option value="sip">SIP</option><option value="boats">BOATS</option></select></label>}
        <button className="market-button secondary" type="submit" disabled={!!busy || !!pendingIngestion}>{busy === "import" ? "Importing…" : "Import CSV locally"}</button>
      </form>
      <p className="market-help">CSV needs session, symbol, open, high, low, close, and volume columns. You may add adjusted prices, adjusted volume, dividend_cash, split_factor, and corporate_actions_status (unknown, snapshot, or verified). Missing status defaults to unknown. Mark a row verified only as an operator attestation that its corporate-action data is complete for the intended interval; it is not independent proof. Choose one symbol and date range above. Import requires a configured v2 Tiingo or Alpaca review with local retention allowed. The plan-tier label must match that review; for Alpaca, select its reviewed feed. The attached review is an operator attestation, not independent proof of provider rights.</p>
        </section>
        <section className={styles.workflow} aria-labelledby="market-search-title">
          <h3 id="market-search-title" className={styles.workflowTitle}>Search stored symbols</h3>
      <form className="market-controls" onSubmit={searchStored}>
        <label>SEARCH STORED SYMBOLS<input aria-label="Search stored symbols" value={instrumentQuery} onChange={(event) => { storedSearchId.current += 1; setInstrumentQuery(event.target.value); setStoredInstruments([]); setDidSearch(false); setSearchError(""); }} maxLength={16} placeholder="SP" /></label>
        <button className="market-button secondary" type="submit">Search locally stored</button>
      </form>
      <p className="market-help">Search covers symbols with locally persisted bars only (up to 20 prefix matches); unimported assets are not listed.</p>
      {searchError && <div className="error-banner" role="alert">{searchError}</div>}
      <p className="market-help" role="status">{didSearch && !searchError ? (storedInstruments.length === 1 ? "1 locally stored symbol matched." : storedInstruments.length ? `${storedInstruments.length} locally stored symbols matched.` : "No locally stored symbols matched this search.") : ""}</p>
      {storedInstruments.length > 0 && <div className="table-scroll" role="region" aria-label="Stored symbols matching search" tabIndex={0}><table><caption>Locally stored symbols matching the search</caption><thead><tr><th scope="col">SYMBOL</th><th scope="col">FIRST SESSION</th><th scope="col">LAST SESSION</th><th scope="col">STORED BARS</th><th scope="col" aria-label="ACTIONS"></th></tr></thead><tbody>{storedInstruments.map((instrument) => <tr key={instrument.symbol}><td>{instrument.symbol}</td><td>{instrument.first_session}</td><td>{instrument.last_session}</td><td>{instrument.bar_count}</td><td><button className="market-button secondary" type="button" aria-label={`Use ${instrument.symbol} as instrument symbol`} disabled={!!busy} onClick={() => { clearSelectedHistory(); setSymbol(instrument.symbol); }}>Use symbol</button></td></tr>)}</tbody></table></div>}
        </section>
      </div>
      {error && <div className="error-banner" role="alert">{error}</div>}
      {(ingestionStatus || pendingIngestion) && <div className="market-help"><p role="status">{ingestionStatus || `Market data job #${pendingIngestion?.id} is waiting for a status check.`}{pendingIngestion ? " Use Check status to follow this job. When a status check confirms completion, the persisted history and quality report refresh automatically if the selected symbol and date range match the job." : ""}</p>{pendingIngestion && <button className="market-button secondary" type="button" disabled={!!busy} onClick={() => void checkPendingIngestion()}>{busy === "ingest" ? "Checking…" : `Check status for job #${pendingIngestion.id}`}</button>}</div>}
      <section className={styles.results} aria-labelledby="market-results-title">
      <h3 id="market-results-title" className={styles.workflowTitle}>Selected history</h3>
      <div className="market-facts">
        <div><span>COVERAGE</span><strong>{coverage}</strong></div>
        <div><span>PROVIDER / LICENSE</span><strong>{providers.length ? providers.join("; ") : bars ? "Unavailable in returned records" : "Not loaded"}</strong></div>
        <div><span>DATA TYPE</span><strong>{bars?.length ? [...new Set(bars.map(dataOrigin))].join("; ") : bars ? "Unavailable in returned records" : "Not loaded"}</strong></div>
      </div>
      {bars && bars.length > 0 && <p className="market-help" role="status">Stored operator-review metadata: {reviewCoverage.reviewed} of {reviewCoverage.total} returned bars have an attestation; {reviewCoverage.missing} have none. This metadata does not establish legal clearance.</p>}
      {rightsReviews.size > 0 && <div className="market-help" role="group" aria-label="Provider rights attestations">
        <div className="market-subhead">OPERATOR RIGHTS ATTESTATION</div>
        <p>Unverified operator attestation. This does not establish legal clearance.</p>
        <ul>{[...rightsReviews.values()].map((review) => <li key={JSON.stringify(review)}>
          {review.provider} · {review.plan_tier}{review.feed ? <> · feed {review.feed}</> : null} · reviewed {review.reviewed_on} · {rightsReviewSummary(review)} · terms: {review.terms_url}
        </li>)}</ul>
      </div>}
      {bars && bars.length > 0 && <div className="chart-wrap"><div className="market-subhead">DAILY OHLC · PRICE CURRENCY UNSPECIFIED · VOLUME (SHARES)</div>{priceChart(bars)}<details><summary>View daily OHLCV records</summary><div className="table-scroll" role="region" aria-label="Daily OHLCV records" tabIndex={0}><table><caption>Persisted daily bars · raw and adjusted OHLCV · price currency unspecified · volume in shares</caption><thead><tr><th scope="col">Session</th><th scope="col">Raw open</th><th scope="col">Raw high</th><th scope="col">Raw low</th><th scope="col">Raw close</th><th scope="col">Raw volume (shares)</th><th scope="col">Adjusted open</th><th scope="col">Adjusted high</th><th scope="col">Adjusted low</th><th scope="col">Adjusted close</th><th scope="col">Adjusted volume (shares)</th></tr></thead><tbody>{bars.map((bar) => <tr key={bar.session}><td>{bar.session}</td><td>{bar.open}</td><td>{bar.high}</td><td>{bar.low}</td><td>{bar.close}</td><td>{bar.volume}</td><td>{bar.adjusted_open ?? "—"}</td><td>{bar.adjusted_high ?? "—"}</td><td>{bar.adjusted_low ?? "—"}</td><td>{bar.adjusted_close ?? "—"}</td><td>{bar.adjusted_volume ?? "—"}</td></tr>)}</tbody></table></div></details></div>}
      {bars?.length === 0 && <div className="market-empty">No persisted bars were returned for this symbol and date range.</div>}
      <div className="market-reports">
        <div><span>DATA QUALITY</span><strong>{quality ? `${quality.valid ? "Valid" : "Issues found"} · ${quality.duplicate_sessions.length} duplicate · ${quality.unexpected_sessions.length} unexpected` : qualityError ? "Report unavailable" : bars ? "Loading report…" : "Not loaded"}</strong></div>
        <div><span>MISSING SESSIONS</span><strong>{quality ? `${quality.missing_sessions.length} missing · ${quality.observed_sessions} observed / ${quality.expected_sessions} expected` : qualityError ? "Report unavailable" : bars ? "Loading report…" : "Not loaded"}</strong>
          {quality && quality.missing_sessions.length > 0 && <details><summary>Show missing sessions</summary><ul>{quality.missing_sessions.map((session) => <li key={session}>{session}</li>)}</ul></details>}
        </div>
        <div><span>CORPORATE-ACTION COVERAGE</span><strong>{quality ? `${quality.corporate_actions_status_counts.verified} verified · ${quality.corporate_actions_status_counts.snapshot} snapshot · ${quality.corporate_actions_status_counts.unknown} unknown rows` : qualityError ? "Report unavailable" : bars ? "Loading report…" : "Not loaded"}</strong><p className="market-help">Status describes corporate-action data completeness for this interval; it does not verify provider rights or data provenance. For operator-supplied CSV, “verified” is an operator attestation, not independent proof. Raw action-sensitive calculations require verified coverage for the full interval.</p></div>
        <div><span>STORED RANGE FINGERPRINT</span><strong>{quality?.snapshot_sha256 ? `SHA-256 fingerprint of bars currently stored in the requested range: ${quality.snapshot_sha256}` : qualityError ? "Report unavailable" : bars ? "Fingerprint unavailable" : "Not loaded"}</strong></div>
        <div><span>DATASET VERSION</span><strong>Unavailable — the API exposes a content fingerprint, not a dataset-version identifier.</strong></div>
      </div>
      {qualityError && <div className="market-help" role="status">Quality report unavailable: {qualityError} Retrieved bars are still shown above.</div>}
      <div className="market-actions"><div className="market-subhead">CORPORATE ACTIONS</div>{!bars ? <p>Retrieve history to inspect returned cash-distribution and split fields.</p> : <><p>{bars.length === 0 ? "Corporate-action coverage cannot be assessed because no bars were returned." : bars.every((bar) => bar.corporate_actions_status === "verified") ? actions.length === 0 && actionEvents.length === 0 ? "No action values or provider events are reported for rows marked verified." : "Reported action values or provider events are shown for rows marked verified." : actions.length === 0 && actionEvents.length === 0 ? "Corporate-action status is unverified for some or all rows. No action values or provider events are reported, and their absence does not confirm that none occurred." : "Corporate-action status is unverified for some or all rows. Reported action values or provider events are shown, but coverage is unverified."}</p>{actions.length > 0 && <div className="table-scroll" role="region" aria-label="Reported corporate actions" tabIndex={0}><table><caption>Corporate actions reported in persisted daily bars</caption><thead><tr><th scope="col">SESSION</th><th scope="col">CASH DISTRIBUTION / POST-SPLIT SHARE · CURRENCY UNSPECIFIED</th><th scope="col">SPLIT RATIO</th></tr></thead><tbody>{actions.map((bar) => <tr key={bar.session}><td>{bar.session}</td><td>{bar.dividend_cash}</td><td>{bar.split_factor}</td></tr>)}</tbody></table></div>}{actionEvents.length > 0 && <div className="table-scroll" role="region" aria-label="Corporate action event provenance" tabIndex={0}><table><caption>Persisted provider corporate-action event provenance</caption><thead><tr><th scope="col">EFFECTIVE DATE</th><th scope="col">ACTION TYPE</th><th scope="col">PROCESS DATE</th><th scope="col">EVENT ID</th><th scope="col">RECORD SHA-256</th></tr></thead><tbody>{actionEvents.map((event) => <tr key={event.event_id}><td>{event.effective_date}</td><td>{event.action_type}</td><td>{event.process_date}</td><td><code>{event.event_id}</code></td><td><code>{event.record_sha256}</code></td></tr>)}</tbody></table></div>}</>}</div>
      </section>
    </section>
  </section>;
}
