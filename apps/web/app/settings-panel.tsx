"use client";

import { useEffect, useState } from "react";
import { ActiveModel, api, Diagnostics, RegisteredModel, RightsReview, StorageUsage } from "./api-client";
import SectionHeading from "./section-heading";
import { settingsCommands } from "./settings-command";

function bytes(value: number) {
  if (value < 1024) return `${value} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let size = value / 1024;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${size.toFixed(1)} ${units[unit]}`;
}

function rightsReviewValue(value: boolean | undefined) {
  if (value === true) return "yes in operator review (unverified)";
  if (value === false) return "no in operator review (unverified)";
  return "unknown (not recorded)";
}

function rightsReviewSummary(review: RightsReview) {
  const scopes: [string, boolean | undefined][] = [
    ["Local retention", review.local_retention_allowed],
    ["Derived artifacts", review.derived_artifacts_allowed],
    ["Cloud processing", review.cloud_processing_allowed],
    ["Personal research", review.personal_research_allowed],
    ["Local visualization", review.local_visualization_allowed],
    ["Redistribution", review.redistribution_allowed],
  ];
  return scopes.map(([scope, value]) => `${scope}: ${rightsReviewValue(value)}`).join(" · ");
}

function rightsReviewCompleteness(review: RightsReview) {
  return review.rights_review_version === 2
    ? "v2 complete schema"
    : "v1 incomplete: personal research, local visualization, and redistribution are unknown";
}

export default function SettingsPanel() {
  const [diagnostics, setDiagnostics] = useState<Diagnostics | null>(null);
  const [error, setError] = useState("");
  const [models, setModels] = useState<RegisteredModel[] | null | "unavailable">(null);
  const [activeModels, setActiveModels] = useState<ActiveModel[] | null | "unavailable">(null);
  const [executionAssumptions, setExecutionAssumptions] = useState<{ commission_bps: number; slippage_bps: number; participation_rate: number } | null | "unavailable">(null);
  const [brokerStatus, setBrokerStatus] = useState("Loading…");
  const [storageUsage, setStorageUsage] = useState<StorageUsage | null>(null);
  const [storageBusy, setStorageBusy] = useState(false);
  const [storageError, setStorageError] = useState("");
  const [riskWeight, setRiskWeight] = useState<string | null>(null);
  const [riskBusy, setRiskBusy] = useState(false);
  const [riskError, setRiskError] = useState("");
  const [riskSaved, setRiskSaved] = useState(false);
  const [logClearBusy, setLogClearBusy] = useState(false);
  const [logClearError, setLogClearError] = useState("");
  const [logClearStatus, setLogClearStatus] = useState("");
  const [logRefreshBusy, setLogRefreshBusy] = useState(false);
  const [logRefreshError, setLogRefreshError] = useState("");
  const [backupCommandStatus, setBackupCommandStatus] = useState("");
  const [resetCommandStatus, setResetCommandStatus] = useState("");
  const [tiingoToken, setTiingoToken] = useState("");
  const [alpacaApiKey, setAlpacaApiKey] = useState("");
  const [alpacaSecretKey, setAlpacaSecretKey] = useState("");
  const [credentialBusy, setCredentialBusy] = useState(false);
  const [credentialMessage, setCredentialMessage] = useState("");
  const [credentialError, setCredentialError] = useState("");

  const commands = settingsCommands(diagnostics?.data_dir);
  const maxSymbolWeight = diagnostics?.risk_limits.local_paper_max_symbol_weight ?? null;

  useEffect(() => {
    api.diagnostics().then(setDiagnostics).catch((err: unknown) => {
      setError(err instanceof Error ? err.message : "Could not load local diagnostics.");
    });
  }, []);

  async function calculateStorageUsage() {
    setStorageBusy(true);
    setStorageError("");
    setStorageUsage(null);
    try {
      setStorageUsage(await api.storageUsage());
    } catch (err) {
      setStorageError(err instanceof Error ? err.message : "Could not calculate storage use.");
    } finally {
      setStorageBusy(false);
    }
  }

  async function clearServiceLog() {
    if (!window.confirm("Clear the local service log? This cannot be undone.")) return;
    setLogClearBusy(true);
    setLogClearError("");
    setLogClearStatus("");
    setLogRefreshError("");
    try {
      const result = await api.clearServiceLog();
      if (!result.cleared) {
        setLogClearStatus("The service log was already empty.");
      } else {
        setLogClearStatus("Service log cleared.");
      }
      setStorageUsage(null);
      try {
        setDiagnostics(await api.diagnostics());
      } catch {
        setLogClearError("Service log action completed, but diagnostics could not be refreshed.");
      }
    } catch (err) {
      setLogClearError(err instanceof Error ? err.message : "Could not clear the service log.");
    } finally {
      setLogClearBusy(false);
    }
  }

  async function refreshDiagnostics() {
    setLogRefreshBusy(true);
    setLogRefreshError("");
    setLogClearError("");
    setLogClearStatus("");
    try {
      setDiagnostics(await api.diagnostics());
      setError("");
    } catch (err) {
      setLogRefreshError(err instanceof Error ? err.message : "Could not refresh diagnostics and the service log.");
    } finally {
      setLogRefreshBusy(false);
    }
  }

  async function copyBackupCommands(restore: boolean) {
    if (!commands) return;
    if (
      restore &&
      !window.confirm(
        "Copy restore commands to the clipboard? Running them will stop QuantLab and restore into a new directory; existing data will not be replaced.",
      )
    ) {
      return;
    }
    const command = restore ? commands.restore : commands.backup;
    try {
      await navigator.clipboard.writeText(command.trim());
      setBackupCommandStatus(restore ? "Restore commands copied. Review the archive and destination before running them." : "Backup commands copied.");
    } catch {
      setBackupCommandStatus("Could not access the clipboard. Copy the commands shown below.");
    }
  }

  async function copyResetCommands() {
    if (!commands) return;
    if (!window.confirm("Copy commands to irreversibly delete all managed QuantLab database and data directories, including local paper accounts, orders, and fills? The commands must be run in Terminal after stopping QuantLab. The app installation, macOS Keychain credentials, and backups outside QUANTLAB_DATA_DIR are preserved.")) return;
    try {
      await navigator.clipboard.writeText(commands.reset);
      setResetCommandStatus("Reset commands copied. Review the destructive effects above before running them in Terminal.");
    } catch {
      setResetCommandStatus("Could not access the clipboard. Copy the commands shown below.");
    }
  }

  async function saveCredentials(credentials: { provider: "tiingo"; token: string } | { provider: "alpaca"; api_key: string; secret_key: string }) {
    setCredentialBusy(true);
    setCredentialError("");
    setCredentialMessage("");
    try {
      await api.saveProviderCredentials(credentials);
      setTiingoToken("");
      setAlpacaApiKey("");
      setAlpacaSecretKey("");
      setCredentialMessage("Credentials saved to macOS Keychain. Values are not shown again.");
      try {
        setDiagnostics(await api.diagnostics());
      } catch {
        setCredentialMessage("Credentials saved, but Settings could not refresh their status.");
      }
    } catch (err) {
      setCredentialError(err instanceof Error ? err.message : "Could not save credentials.");
    } finally {
      setCredentialBusy(false);
    }
  }

  async function clearCredentials(provider: "tiingo" | "alpaca") {
    if (!window.confirm(`Remove saved ${provider === "tiingo" ? "Tiingo" : "Alpaca paper"} credentials from macOS Keychain?`)) return;
    setCredentialBusy(true);
    setCredentialError("");
    setCredentialMessage("");
    try {
      await api.clearProviderCredentials(provider);
      if (provider === "tiingo") {
        setTiingoToken("");
      } else {
        setAlpacaApiKey("");
        setAlpacaSecretKey("");
      }
      setCredentialMessage("Saved Keychain credentials removed.");
      try {
        setDiagnostics(await api.diagnostics());
      } catch {
        setCredentialMessage("Credentials removed, but Settings could not refresh their status.");
      }
    } catch (err) {
      setCredentialError(err instanceof Error ? err.message : "Could not clear credentials.");
    } finally {
      setCredentialBusy(false);
    }
  }

  useEffect(() => {
    api.listModels().then(setModels).catch(() => setModels("unavailable"));
    api.listActiveModels().then(setActiveModels).catch(() => setActiveModels("unavailable"));
    api.listPaperTradingAccounts().then(accounts => accounts[0] ? api.getPaperTradingAccount(accounts[0].id) : null)
      .then(detail => setExecutionAssumptions(detail?.execution_assumptions ?? null)).catch(() => setExecutionAssumptions("unavailable"));
    api.getAlpacaPaperSnapshot().then(result => setBrokerStatus(result.status.replaceAll("_", " "))).catch(() => setBrokerStatus("unavailable"));
  }, []);

  return <section id="settings" className="settings-section">
    <SectionHeading index="09" title="Settings & diagnostics" aside={<span className="count">LOCAL CONFIGURATION</span>} />
    {error && <div className="error-banner" role="alert">{error}</div>}
    {!diagnostics && (error
      ? <div className="settings-state">
          <button type="button" className="market-button secondary" onClick={() => void refreshDiagnostics()} disabled={logRefreshBusy}>
            {logRefreshBusy ? "Retrying…" : "Retry diagnostics"}
          </button>
          {logRefreshError && <p className="error-banner" role="alert">{logRefreshError}</p>}
        </div>
      : <div className="settings-state" role="status" aria-live="polite">Loading local diagnostics…</div>)}
    {diagnostics && <>
      <dl className="settings-facts">
        <div><dt>APPLICATION</dt><dd>{diagnostics.status}</dd></div>
        <div><dt>BACKTEST WORKER THREAD</dt><dd>{diagnostics.workers.backtest}</dd></div>
        <div><dt>SUPERVISED PAPER WORKER THREAD</dt><dd>{diagnostics.workers.supervised_paper_sessions}</dd></div>
        <div><dt>VERSION</dt><dd>{diagnostics.app_version}</dd></div>
        <div><dt>DATA DIRECTORY</dt><dd>{diagnostics.data_dir}</dd></div>
        <div><dt>DISK AVAILABLE</dt><dd>{bytes(diagnostics.storage.free_bytes)} / {bytes(diagnostics.storage.total_bytes)}</dd></div>
      </dl>
      <p className="settings-state">Worker status reports thread liveness only; it does not confirm queued work is progressing.</p>
      {diagnostics.status === "degraded" && <p className="error-banner" role="alert">A background worker thread is unavailable. Backtest jobs or supervised paper sessions may not run; restart QuantLab to recreate the worker.</p>}
      <section className="settings-box" aria-label="Market data provider configuration">
        <h3>Market data provider</h3>
        <dl className="settings-facts">
          <div><dt>LEGACY TIINGO ROUTE</dt><dd>{diagnostics.market_data_provider.provider}</dd></div>
          <div><dt>API TOKEN</dt><dd>{diagnostics.market_data_provider.token_configured ? "Configured" : "Not configured"}</dd></div>
          <div><dt>RIGHTS REVIEW</dt><dd>{diagnostics.market_data_provider.rights_review_configured ? "Configured" : "Not configured"}</dd></div>
          {diagnostics.market_data_provider.rights_review && <div><dt>PLAN / REVIEWED</dt><dd>{diagnostics.market_data_provider.rights_review.plan_tier} / {diagnostics.market_data_provider.rights_review.reviewed_on}</dd></div>}
          {diagnostics.market_data_provider.rights_review && <div><dt>REVIEW VERSION</dt><dd>{rightsReviewCompleteness(diagnostics.market_data_provider.rights_review)}</dd></div>}
        </dl>
        <p className="settings-state">{diagnostics.market_data_provider.token_environment_override ? "The service environment overrides any saved Keychain token." : "Credentials are stored in macOS Keychain and are never returned to the browser."} {diagnostics.market_data_provider.rights_review && rightsReviewSummary(diagnostics.market_data_provider.rights_review)}. The configured review is an operator attestation; it does not verify terms or establish legal clearance.</p>
        <form onSubmit={event => { event.preventDefault(); void saveCredentials({ provider: "tiingo", token: tiingoToken }); }}>
          <label htmlFor="tiingo-token">Tiingo API token</label>
          <input id="tiingo-token" type="password" autoComplete="new-password" value={tiingoToken} onChange={event => setTiingoToken(event.target.value)} required />
          <button type="submit" className="market-button secondary" disabled={credentialBusy || logRefreshBusy || logClearBusy || riskBusy}>{credentialBusy ? "Saving…" : "Save Tiingo token"}</button>
          <button type="button" className="market-button secondary" onClick={() => void clearCredentials("tiingo")} disabled={credentialBusy || logRefreshBusy || logClearBusy || riskBusy}>Clear saved token</button>
        </form>
        {credentialError && <p className="error-banner" role="alert">{credentialError}</p>}
        {credentialMessage && <p className="settings-state" role="status">{credentialMessage}</p>}
        <h3>Alpaca historical data</h3>
        <dl className="settings-facts">
          <div><dt>ACCOUNT KEYS</dt><dd>{diagnostics.alpaca_market_data.api_key_configured && diagnostics.alpaca_market_data.secret_key_configured ? "Configured" : "Not configured"}</dd></div>
          <div><dt>RIGHTS REVIEW</dt><dd>{diagnostics.alpaca_market_data.rights_review_configured ? "Configured" : "Not configured"}</dd></div>
          {diagnostics.alpaca_market_data.rights_review && <div><dt>FEED / PLAN / REVIEWED</dt><dd>{diagnostics.alpaca_market_data.rights_review.feed} / {diagnostics.alpaca_market_data.rights_review.plan_tier} / {diagnostics.alpaca_market_data.rights_review.reviewed_on}</dd></div>}
          {diagnostics.alpaca_market_data.rights_review && <div><dt>REVIEW VERSION</dt><dd>{rightsReviewCompleteness(diagnostics.alpaca_market_data.rights_review)}</dd></div>}
        </dl>
        <p className="settings-state">Historical Alpaca ingestion reuses the saved Alpaca account keys and requires an `ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON` environment review with local retention affirmatively attested. The API pins the reviewed feed to queued work and stores raw and all-adjusted bars plus a corporate-action snapshot locally. {diagnostics.alpaca_market_data.rights_review && rightsReviewSummary(diagnostics.alpaca_market_data.rights_review)}. Provider rights and action completeness remain unverified; this flow does not upload market data to Colab. The review is an operator attestation, not proof of provider permissions.</p>
      </section>
      <section className="settings-box" aria-label="Local paper trading risk limits">
        <h3>Risk limits</h3>
        <dl className="settings-facts">
          <div><dt>LOCAL PAPER MAX SYMBOL WEIGHT</dt><dd>{maxSymbolWeight === null ? "Unavailable" : `${(maxSymbolWeight * 100).toFixed(0)}% of equity`}</dd></div>
        </dl>
        <p className="settings-state">{maxSymbolWeight === null ? "Paper trading remains blocked until this risk limit is restored." : "The limit includes held shares and pending or proposed buys."}</p>
        <form onSubmit={async event => {
          event.preventDefault();
          if (maxSymbolWeight === null) return;
          const percent = riskWeight === null
            ? maxSymbolWeight * 100
            : Number(riskWeight);
          const weight = percent / 100;
          if (!Number.isFinite(weight) || weight < 0 || weight > 0.2) {
            setRiskError("Enter a value from 0% to 20%.");
            setRiskSaved(false);
            return;
          }
          setRiskBusy(true);
          setRiskError("");
          setRiskSaved(false);
          try {
            const result = await api.updateRiskLimits(weight);
            setDiagnostics(current => current ? { ...current, risk_limits: result } : current);
            setRiskWeight(null);
            setRiskSaved(true);
          } catch (err) {
            setRiskError(err instanceof Error ? err.message : "Could not save the risk limit.");
          } finally {
            setRiskBusy(false);
          }
        }}>
          <label htmlFor="local-paper-symbol-weight">Maximum symbol weight (%)</label>
          <input id="local-paper-symbol-weight" type="number" min="0" max="20" step="0.1" required disabled={riskBusy || maxSymbolWeight === null}
            value={maxSymbolWeight === null ? "" : riskWeight ?? (maxSymbolWeight * 100).toFixed(1)}
            onChange={event => { setRiskWeight(event.target.value); setRiskError(""); setRiskSaved(false); }} />
          <p className="settings-state">The service enforces a hard 20% ceiling. A 0% limit blocks new buys. Lowering this limit does not liquidate holdings or cancel accepted orders.</p>
          <button type="submit" className="market-button secondary" disabled={riskBusy || maxSymbolWeight === null || credentialBusy || logRefreshBusy || logClearBusy}>{riskBusy ? "Saving…" : "Save risk limit"}</button>
          {riskError && <p className="error-banner" role="alert">{riskError}</p>}
          {riskSaved && <p className="settings-state" role="status">Risk limit saved.</p>}
        </form>
      </section>
      <section className="settings-box" aria-label="Model management status">
        <h3>Models</h3>
        <dl className="settings-facts">
          <div><dt>REGISTERED</dt><dd>{models === null ? "Loading…" : models === "unavailable" ? "Unavailable" : models.length}</dd></div>
          <div><dt>ACTIVE</dt><dd>{activeModels === null ? "Loading…" : activeModels === "unavailable" ? "Unavailable" : activeModels.length}</dd></div>
        </dl>
        <p className="settings-state"><a href="#research-models">Open model registry and activation controls</a></p>
      </section>
      <section className="settings-box" aria-label="Trading assumptions and broker connection">
        <h3>Trading assumptions and broker</h3>
        <dl className="settings-facts">
          <div><dt>LOCAL PAPER EXECUTION</dt><dd>{executionAssumptions === "unavailable" ? "Unavailable" : executionAssumptions ? `${executionAssumptions.commission_bps} bps commission · ${executionAssumptions.slippage_bps} bps slippage · ${(executionAssumptions.participation_rate * 100).toFixed(0)}% volume cap` : "No local paper account"}</dd></div>
          <div><dt>ALPACA PAPER</dt><dd>{brokerStatus}</dd></div>
        </dl>
        <p className="settings-state">{diagnostics.broker_credentials.environment_override ? "The service environment overrides saved Keychain credentials." : "Saved broker credentials are read only by the local API and never returned to the browser."}</p>
        <form onSubmit={event => { event.preventDefault(); void saveCredentials({ provider: "alpaca", api_key: alpacaApiKey, secret_key: alpacaSecretKey }); }}>
          <label htmlFor="alpaca-api-key">Alpaca paper API key</label>
          <input id="alpaca-api-key" type="password" autoComplete="new-password" value={alpacaApiKey} onChange={event => setAlpacaApiKey(event.target.value)} required />
          <label htmlFor="alpaca-secret-key">Alpaca paper secret key</label>
          <input id="alpaca-secret-key" type="password" autoComplete="new-password" value={alpacaSecretKey} onChange={event => setAlpacaSecretKey(event.target.value)} required />
          <button type="submit" className="market-button secondary" disabled={credentialBusy || logRefreshBusy || logClearBusy || riskBusy}>{credentialBusy ? "Saving…" : "Save Alpaca paper credentials"}</button>
          <button type="button" className="market-button secondary" onClick={() => void clearCredentials("alpaca")} disabled={credentialBusy || logRefreshBusy || logClearBusy || riskBusy}>Clear saved credentials</button>
        </form>
        <p className="settings-state"><a href="#paper-trading">Open paper trading and read-only broker snapshot</a></p>
      </section>
      <section className="settings-box" aria-label="Storage locations">
        <h3>Storage locations</h3>
        <p className="settings-state">Storage use scans managed files and may take time for large datasets. It runs only when requested.</p>
        <button type="button" className="market-button secondary" onClick={() => void calculateStorageUsage()} disabled={storageBusy || logClearBusy}>{storageBusy ? "Calculating…" : "Calculate storage use"}</button>
        {storageError && <p className="error-banner" role="alert">{storageError}</p>}
        <div role="status">{storageUsage && <p className="settings-state">Managed storage total: {bytes(storageUsage.total_bytes)}</p>}</div>
        <div className="table-scroll" role="region" aria-label="Managed storage locations and usage table" tabIndex={0}><table><caption>Managed storage locations and usage</caption><thead><tr><th scope="col">AREA</th><th scope="col">PATH</th><th scope="col">STATUS</th><th scope="col">SIZE</th></tr></thead><tbody>
          {Object.entries(diagnostics.storage_paths).map(([name, item]) => <tr key={name}><td>{name.replaceAll("_", " ")}</td><td>{item.path}</td><td>{item.exists ? "Available" : "Not created"}</td><td>{storageUsage ? bytes(storageUsage.areas[name] ?? 0) : "Not calculated"}</td></tr>)}
        </tbody></table></div>
      </section>
      <section className="settings-box" aria-label="Backup and restore instructions">
        <h3>Backup and restore</h3>
        <p className="settings-state">Backups require QuantLab to be stopped. The commands use the active data directory ({diagnostics.data_dir}); save the archive outside it.</p>
        <button type="button" className="market-button secondary" onClick={() => void copyBackupCommands(false)} disabled={!commands}>Copy backup commands</button>
        <pre className="settings-log" role="region" aria-label="Backup commands" tabIndex={0}>{commands?.backup ?? "Waiting for the active data directory…"}</pre>
        <p className="settings-state">Restore requires confirmation, targets a new directory, and never replaces existing data. After restoring, start QuantLab with that directory.</p>
        <button type="button" className="market-button secondary" onClick={() => void copyBackupCommands(true)} disabled={!commands}>Copy restore commands…</button>
        <pre className="settings-log" role="region" aria-label="Restore commands" tabIndex={0}>{commands?.restore ?? "Waiting for the active data directory…"}</pre>
        {backupCommandStatus && <p className="settings-state" role="status">{backupCommandStatus}</p>}
      </section>
      <section className="settings-box" aria-label="Reset local data">
        <h3>Reset local data</h3>
        <p className="settings-state">Run these commands in Terminal only after stopping QuantLab. At the prompt, type DELETE QUANTLAB DATA. Reset irreversibly removes all managed database and data directories, including local paper accounts, orders, and fills. It preserves the app installation, macOS Keychain credentials, and backups stored outside QUANTLAB_DATA_DIR. Colab/Drive artifacts are separate copies and are not removed.</p>
        <button type="button" className="market-button secondary" onClick={() => void copyResetCommands()} disabled={!commands}>Copy reset commands…</button>
        <pre className="settings-log" role="region" aria-label="Reset commands" tabIndex={0}>{commands?.reset ?? "Waiting for the active data directory…"}</pre>
        {resetCommandStatus && <p className="settings-state" role="status">{resetCommandStatus}</p>}
      </section>
      <section className="settings-box" aria-label="Recent service log">
        <h3>{diagnostics.log.name}<span>{bytes(diagnostics.log.size_bytes)} · latest 100 lines</span></h3>
        <p className="settings-state">Clearing removes the current service log; new entries may appear while QuantLab is running.</p>
        <button type="button" className="market-button secondary" onClick={() => void refreshDiagnostics()} disabled={logClearBusy || logRefreshBusy || credentialBusy || riskBusy}>{logRefreshBusy ? "Refreshing…" : "Refresh diagnostics and log"}</button>
        <button type="button" className="market-button secondary" onClick={() => void clearServiceLog()} disabled={logClearBusy || logRefreshBusy || credentialBusy || riskBusy || storageBusy}>{logClearBusy ? "Clearing…" : "Clear service log"}</button>
        {logRefreshError && <p className="error-banner" role="alert">{logRefreshError} Showing the last successful diagnostics and service log; they may be stale.</p>}
        {logClearError && <p className="error-banner" role="alert">{logClearError}</p>}
        {logClearStatus && <p className="settings-state" role="status">{logClearStatus}</p>}
        {diagnostics.log.lines.length ? <pre className="settings-log" role="region" aria-label="Latest 100 service log lines" tabIndex={0}>{diagnostics.log.lines.join("\n")}</pre> : <p className="settings-state">No service log has been written yet.</p>}
      </section>
    </>}
  </section>;
}
