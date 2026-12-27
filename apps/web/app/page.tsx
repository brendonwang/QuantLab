"use client";

import { ChangeEvent, FormEvent, MouseEvent, useCallback, useEffect, useRef, useState } from "react";
import { api, DefaultETFUniverse, RegisteredModel, Strategy } from "./api-client";
import { parseEligibilityCsv } from "./eligibility-csv.mjs";
import MarketDataPanel from "./market-data-panel";
import BacktestingPanel from "./backtesting-panel";
import BacktestOverview from "./backtest-overview";
import PortfolioPanel from "./portfolio-panel";
import PaperTradingPanel from "./paper-trading-panel";
import SettingsPanel from "./settings-panel";
import ResearchModelsPanel from "./research-models-panel";
import SectionHeading from "./section-heading";
import { documentNavigationScrollBehavior, focusNavigationTarget, horizontalNavigationScrollLeft, mobileNavigationScrollBehavior } from "./navigation-shell.mjs";

const isBacktestEligibleModel = (model: RegisteredModel) =>
  model.target === "absolute_five_session_open_to_open_return" &&
  (model.rights_status === "affirmative" || model.rights_status === "synthetic_only_not_market_evidence");

export default function Home() {
  const [health, setHealth] = useState<"loading" | "online" | "offline">("loading");
  const [strategies, setStrategies] = useState<Strategy[]>([]);
  const [strategiesLoaded, setStrategiesLoaded] = useState(false);
  const [models, setModels] = useState<RegisteredModel[] | null>(null);
  const [modelsError, setModelsError] = useState("");
  const [demoBacktest, setDemoBacktest] = useState<{ strategyId: number; start: string; end: string } | null>(null);
  const [backtestRefreshKey, setBacktestRefreshKey] = useState(0);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState("");
  const [operationError, setOperationError] = useState("");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [configText, setConfigText] = useState("{}");
  const [eligibilityPreview, setEligibilityPreview] = useState<Record<string, string[]> | null>(null);
  const [defaultUniverse, setDefaultUniverse] = useState<DefaultETFUniverse | null>(null);
  const [eligibilityError, setEligibilityError] = useState("");
  const [eligibilityActivity, setEligibilityActivity] = useState("");
  const [eligibilityImporting, setEligibilityImporting] = useState(false);
  const eligibilityImportBusy = useRef(false);
  const [modelArtifactId, setModelArtifactId] = useState("");
  const [editingId, setEditingId] = useState<number | null>(null);
  const [formError, setFormError] = useState("");
  const [strategySaveStatus, setStrategySaveStatus] = useState("");
  const [saving, setSaving] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [activeSection, setActiveSection] = useState<"overview" | "strategies" | "market-data" | "backtesting" | "portfolio" | "paper-trading" | "research-models" | "settings">("overview");
  const mobileNavigationRef = useRef<HTMLElement | null>(null);
  const strategyRequest = useRef(0);
  const modelRequest = useRef(0);
  const sectionLabels = { overview: "Overview", strategies: "Strategies", "market-data": "Market Data", backtesting: "Backtesting", portfolio: "Portfolio", "paper-trading": "Paper Trading", "research-models": "Research / Models", settings: "Settings" };
  const selectedModel = models?.find((model) => model.artifact_id === modelArtifactId);
  const focusNavigationTargetFromLink = (event: MouseEvent<HTMLElement>) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = (event.target as Element).closest<HTMLAnchorElement>("a[href^='#']");
    const target = link && document.getElementById(link.hash.slice(1));
    if (target) focusNavigationTarget(target);
  };

  useEffect(() => {
    const syncSection = () => setActiveSection(location.hash === "#strategies" ? "strategies" : location.hash === "#market-data" ? "market-data" : location.hash === "#backtesting" ? "backtesting" : location.hash === "#portfolio" ? "portfolio" : location.hash === "#paper-trading" ? "paper-trading" : location.hash === "#research-models" ? "research-models" : location.hash === "#settings" ? "settings" : "overview");
    syncSection();
    window.addEventListener("hashchange", syncSection);
    return () => window.removeEventListener("hashchange", syncSection);
  }, []);

  useEffect(() => {
    const documentElement = document.documentElement;
    const previousBehavior = documentElement.style.scrollBehavior;
    const motionPreference = window.matchMedia("(prefers-reduced-motion: reduce)");
    const syncScrollBehavior = () => {
      documentElement.style.scrollBehavior = documentNavigationScrollBehavior(motionPreference.matches, previousBehavior);
    };
    syncScrollBehavior();
    motionPreference.addEventListener("change", syncScrollBehavior);
    return () => {
      motionPreference.removeEventListener("change", syncScrollBehavior);
      documentElement.style.scrollBehavior = previousBehavior;
    };
  }, []);

  useEffect(() => {
    const syncMobileNavigation = () => {
      const navigation = mobileNavigationRef.current;
      const activeLink = navigation?.querySelector<HTMLAnchorElement>('[aria-current="location"]');
      if (!navigation || !activeLink) return;
      const navigationBounds = navigation.getBoundingClientRect();
      const linkBounds = activeLink.getBoundingClientRect();
      const scrollLeft = horizontalNavigationScrollLeft({
        currentScrollLeft: navigation.scrollLeft,
        viewportLeft: navigationBounds.left,
        viewportRight: navigationBounds.right,
        itemLeft: linkBounds.left,
        itemRight: linkBounds.right,
      });
      if (scrollLeft !== navigation.scrollLeft) {
        navigation.scrollTo({
          left: scrollLeft,
          behavior: mobileNavigationScrollBehavior(window.matchMedia("(prefers-reduced-motion: reduce)").matches),
        });
      }
    };
    syncMobileNavigation();
    window.addEventListener("resize", syncMobileNavigation);
    return () => window.removeEventListener("resize", syncMobileNavigation);
  }, [activeSection]);

  const loadStrategies = useCallback(async () => {
    const requestId = ++strategyRequest.current;
    setLoading(true);
    setListError("");
    try {
      const rows = await api.listStrategies();
      if (requestId === strategyRequest.current) {
        setStrategies(rows);
        setStrategiesLoaded(true);
      }
    } catch (err) {
      if (requestId === strategyRequest.current) {
        setListError(err instanceof Error ? err.message : "Could not load strategies.");
      }
    } finally {
      if (requestId === strategyRequest.current) setLoading(false);
    }
  }, []);

  const loadModels = useCallback(async () => {
    const requestId = ++modelRequest.current;
    setModels(null);
    setModelsError("");
    try {
      const rows = await api.listModels();
      if (requestId === modelRequest.current) setModels(rows);
    } catch {
      if (requestId === modelRequest.current) {
        setModelsError("Could not load registered models.");
      }
    }
  }, []);

  useEffect(() => {
    if (activeSection !== "strategies") return;
    void loadModels();
    return () => { modelRequest.current++; };
  }, [activeSection, loadModels]);

  useEffect(() => {
    api.health().then(() => setHealth("online")).catch(() => setHealth("offline"));
    void loadStrategies();
    if (location.hash !== "#strategies") void loadModels();
    return () => { modelRequest.current++; };
  }, [loadModels, loadStrategies]);

  function editStrategy(strategy: Strategy) {
    setStrategySaveStatus("");
    setOperationError("");
    setEditingId(strategy.id);
    setName(strategy.name);
    setDescription(strategy.description ?? "");
    setConfigText(JSON.stringify(strategy.config, null, 2));
    setEligibilityPreview(null);
    setDefaultUniverse(null);
    setEligibilityError("");
    setModelArtifactId(typeof strategy.config.model_artifact_id === "string" ? strategy.config.model_artifact_id : "");
    setFormError("");
    location.hash = "#strategies";
  }

  function resetStrategyForm() {
    setStrategySaveStatus("");
    setOperationError("");
    setEditingId(null);
    setName("");
    setDescription("");
    setConfigText("{}");
    setEligibilityPreview(null);
    setDefaultUniverse(null);
    setEligibilityError("");
    setModelArtifactId("");
    setFormError("");
  }

  async function importEligibilityCsv(event: ChangeEvent<HTMLInputElement>) {
    const input = event.currentTarget;
    const file = input.files?.[0];
    input.value = "";
    if (!file || eligibilityImportBusy.current) return;
    eligibilityImportBusy.current = true;
    setEligibilityImporting(true);
    setEligibilityActivity("Importing membership CSV…");
    setEligibilityError("");
    try {
      const membership = parseEligibilityCsv(await file.text());
      const existing: unknown = JSON.parse(configText);
      if (!existing || Array.isArray(existing) || typeof existing !== "object") {
        throw new Error("Configuration must be a JSON object before importing membership.");
      }
      const next = { ...(existing as Record<string, unknown>) };
      delete next.universe_id;
      setConfigText(JSON.stringify({
        ...next,
        eligibility_source: "Operator supplied CSV",
        eligible_symbols_by_session: membership,
      }, null, 2));
      setEligibilityPreview(membership);
      setDefaultUniverse(null);
    } catch (err) {
      setEligibilityError(err instanceof Error ? err.message : "Could not import membership CSV.");
    } finally {
      eligibilityImportBusy.current = false;
      setEligibilityActivity("");
      setEligibilityImporting(false);
    }
  }

  async function loadDefaultETFUniverse() {
    if (saving || actionBusy || eligibilityImportBusy.current) return;
    let current: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(configText);
      if (!parsed || Array.isArray(parsed) || typeof parsed !== "object") throw new Error();
      current = parsed as Record<string, unknown>;
    } catch {
      setFormError("Configuration must be a valid JSON object before loading the default universe.");
      return;
    }
    const hasManualMembership = Object.prototype.hasOwnProperty.call(current, "eligible_symbols_by_session");
    const hasSectorConstraints = ["sector_exposures_by_session", "max_sector_exposure"]
      .some(key => Object.prototype.hasOwnProperty.call(current, key));
    if ((hasManualMembership || hasSectorConstraints) && !window.confirm(
      `Use the QuantLab default ETF universe?${hasManualMembership ? " This replaces the explicit point-in-time membership." : ""}${hasSectorConstraints ? " This clears stock sector exposure constraints, which do not apply to this ETF universe." : ""}`
    )) return;

    eligibilityImportBusy.current = true;
    setEligibilityImporting(true);
    setEligibilityActivity("Loading the default ETF universe…");
    setEligibilityError("");
    try {
      const universe = await api.getDefaultETFUniverse();
      const validInstruments = Array.isArray(universe.instruments) && universe.instruments.length > 0
        && universe.instruments.every(item => {
          if (!item || typeof item !== "object" || !/^[A-Z][A-Z0-9.-]{0,15}$/.test(item.symbol)
            || typeof item.name !== "string" || !item.name.trim()
            || typeof item.inception_date !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(item.inception_date)) return false;
          const inceptionDate = new Date(`${item.inception_date}T00:00:00.000Z`);
          if (!Number.isFinite(inceptionDate.valueOf()) || inceptionDate.toISOString().slice(0, 10) !== item.inception_date) return false;
          try {
            const source = new URL(item.source_url);
            return source.protocol === "https:" && !source.username && !source.password;
          } catch {
            return false;
          }
        })
        && new Set(universe.instruments.map(item => item.symbol)).size === universe.instruments.length;
      if (universe.universe_id !== "core-etfs-v1" || universe.version !== 1
        || universe.eligibility_rule !== "XNYS sessions on or after each issuer-reported inception date"
        || !Number.isFinite(universe.default_max_weight)
        || universe.default_max_weight <= 0 || universe.default_max_weight > 0.2
        || typeof universe.name !== "string" || !universe.name.trim()
        || typeof universe.eligibility_source !== "string" || !universe.eligibility_source.trim()
        || typeof universe.note !== "string" || !universe.note.trim() || !validInstruments) {
        throw new Error("The default ETF universe response is invalid.");
      }
      const next = { ...current };
      delete next.eligibility_source;
      delete next.eligible_symbols_by_session;
      delete next.sector_exposures_by_session;
      delete next.max_sector_exposure;
      next.universe_id = universe.universe_id;
      if (next.threshold === undefined) next.threshold = 0;
      if (next.max_weight === undefined) next.max_weight = universe.default_max_weight;
      if (next.allocation_method === undefined) next.allocation_method = "equal_weight";
      setConfigText(JSON.stringify(next, null, 2));
      setEligibilityPreview(null);
      setDefaultUniverse(universe);
      setFormError("");
    } catch (err) {
      setEligibilityError(err instanceof Error ? err.message : "Could not load the default ETF universe.");
    } finally {
      eligibilityImportBusy.current = false;
      setEligibilityActivity("");
      setEligibilityImporting(false);
    }
  }

  async function saveStrategy(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving || eligibilityImportBusy.current || actionBusy || !name.trim()) return;
    setStrategySaveStatus("");
    setOperationError("");
    let config: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(configText);
      if (!parsed || Array.isArray(parsed) || typeof parsed !== "object") throw new Error();
      config = parsed as Record<string, unknown>;
    } catch {
      setFormError("Configuration must be a valid JSON object.");
      return;
    }
    const successStatus = editingId === null ? "Strategy created." : "Strategy updated.";
    if (modelArtifactId) config.model_artifact_id = modelArtifactId;
    else delete config.model_artifact_id;
    setSaving(true);
    setFormError("");
    try {
      const payload = {
        name: name.trim(),
        description: description.trim() || null,
        config,
      };
      const saved = editingId === null
        ? await api.createStrategy(payload)
        : await api.updateStrategy(editingId, payload);
      setStrategies(current => [...current.filter(item => item.id !== saved.id), saved]);
      setStrategiesLoaded(true);
      resetStrategyForm();
      await loadStrategies();
      setStrategySaveStatus(successStatus);
    } catch (err) {
      setOperationError(err instanceof Error ? err.message : "Could not save strategy.");
    } finally {
      setSaving(false);
    }
  }

  async function duplicateStrategy(strategy: Strategy) {
    if (saving || actionBusy || eligibilityImportBusy.current) return;
    setStrategySaveStatus("");
    setActionBusy(true);
    setOperationError("");
    try {
      const saved = await api.duplicateStrategy({ name: `${strategy.name.slice(0, 195)} copy`, description: strategy.description ?? undefined, config: strategy.config });
      setStrategies(current => [...current.filter(item => item.id !== saved.id), saved]);
      setStrategiesLoaded(true);
      await loadStrategies();
    } catch (err) {
      setOperationError(err instanceof Error ? err.message : "Could not duplicate strategy.");
    } finally {
      setActionBusy(false);
    }
  }

  async function archiveStrategy(strategy: Strategy) {
    if (saving || actionBusy || eligibilityImportBusy.current || !window.confirm(`Archive "${strategy.name}"? It will be removed from the active strategy list.`)) return;
    setStrategySaveStatus("");
    setActionBusy(true);
    setOperationError("");
    try {
      await api.archiveStrategy(strategy.id);
      setStrategies(current => current.filter(item => item.id !== strategy.id));
      if (editingId === strategy.id) resetStrategyForm();
      await loadStrategies();
    } catch (err) {
      setOperationError(err instanceof Error ? err.message : "Could not archive strategy.");
    } finally {
      setActionBusy(false);
    }
  }

  return (
    <main className="shell">
      <a className="skip-link" href="#main-content">Skip to main content</a>
      <aside className="sidebar">
        <a className="brand" href="#overview"><span className="brand-mark" aria-hidden="true">Q</span><span>QuantLab</span></a>
        <div className="nav-label">WORKSPACE</div>
        <nav aria-label="Main navigation" onClick={focusNavigationTargetFromLink}>
          <a className={`nav-item${activeSection === "overview" ? " active" : ""}`} aria-current={activeSection === "overview" ? "location" : undefined} href="#overview"><span aria-hidden="true">▦</span> Overview</a>
          <a className={`nav-item${activeSection === "strategies" ? " active" : ""}`} aria-current={activeSection === "strategies" ? "location" : undefined} href="#strategies"><span aria-hidden="true">⌁</span> Strategies</a>
          <a className={`nav-item${activeSection === "market-data" ? " active" : ""}`} aria-current={activeSection === "market-data" ? "location" : undefined} href="#market-data"><span aria-hidden="true">⌁</span> Market Data</a>
          <a className={`nav-item${activeSection === "backtesting" ? " active" : ""}`} aria-current={activeSection === "backtesting" ? "location" : undefined} href="#backtesting"><span aria-hidden="true">⌁</span> Backtesting</a>
          <a className={`nav-item${activeSection === "portfolio" ? " active" : ""}`} aria-current={activeSection === "portfolio" ? "location" : undefined} href="#portfolio"><span aria-hidden="true">▤</span> Portfolio</a>
          <a className={`nav-item${activeSection === "paper-trading" ? " active" : ""}`} aria-current={activeSection === "paper-trading" ? "location" : undefined} href="#paper-trading"><span aria-hidden="true">↗</span> Paper Trading</a>
          <a className={`nav-item${activeSection === "research-models" ? " active" : ""}`} aria-current={activeSection === "research-models" ? "location" : undefined} href="#research-models"><span aria-hidden="true">⌁</span> Research / Models</a>
          <a className={`nav-item${activeSection === "settings" ? " active" : ""}`} aria-current={activeSection === "settings" ? "location" : undefined} href="#settings"><span aria-hidden="true">⚙</span> Settings</a>
        </nav>
        <div className="sidebar-bottom"><div className="connection"><i className={health === "online" ? "dot good" : health === "offline" ? "dot bad" : "dot"} />API {health}</div><div className="version">RESEARCH ENVIRONMENT</div></div>
      </aside>

      <section className="main-pane" id="overview">
        <header className="topbar"><div className="mobile-brand">QuantLab</div><nav className="mobile-nav" aria-label="Mobile navigation" ref={mobileNavigationRef} onClick={focusNavigationTargetFromLink} onFocus={({ target }) => {
          if (target.matches("a:focus-visible")) {
            target.scrollIntoView({ behavior: "instant", block: "nearest", inline: "center" });
          }
        }}><a className={activeSection === "overview" ? "active" : ""} aria-current={activeSection === "overview" ? "location" : undefined} href="#overview">Overview</a><a className={activeSection === "strategies" ? "active" : ""} aria-current={activeSection === "strategies" ? "location" : undefined} href="#strategies">Strategies</a><a className={activeSection === "market-data" ? "active" : ""} aria-current={activeSection === "market-data" ? "location" : undefined} href="#market-data">Market</a><a className={activeSection === "backtesting" ? "active" : ""} aria-current={activeSection === "backtesting" ? "location" : undefined} href="#backtesting">Backtest</a><a className={activeSection === "portfolio" ? "active" : ""} aria-current={activeSection === "portfolio" ? "location" : undefined} href="#portfolio">Portfolio</a><a className={activeSection === "paper-trading" ? "active" : ""} aria-current={activeSection === "paper-trading" ? "location" : undefined} href="#paper-trading">Paper</a><a className={activeSection === "research-models" ? "active" : ""} aria-current={activeSection === "research-models" ? "location" : undefined} href="#research-models">Models</a><a className={activeSection === "settings" ? "active" : ""} aria-current={activeSection === "settings" ? "location" : undefined} href="#settings">Settings</a></nav><div className="breadcrumb">Workspace <b>/</b> {sectionLabels[activeSection]}</div><div className="top-status" role="status" aria-live="polite"><i className={health === "online" ? "dot good" : health === "offline" ? "dot bad" : "dot"} />{health === "online" ? "Connected" : health === "offline" ? "API unavailable" : "Connecting"}</div></header>
        <div className="content">
          <div className="heading-row"><div><div className="eyebrow">RESEARCH WORKSPACE</div><h1 id="main-content" tabIndex={-1}>{sectionLabels[activeSection]}</h1><p className="subtitle">Portfolio performance and research activity.</p></div><div className="date-chip">LOCAL <span>·</span> RESEARCH</div></div>

          <BacktestOverview refreshKey={backtestRefreshKey} />

          <SectionHeading index="03" title="Strategies" id="strategies" aside={<span className="count">{loading || listError ? "—" : String(strategies.length).padStart(2, "0")}</span>} />
          {listError && <div className="error-banner" role="alert"><span>{listError}</span><button onClick={() => void loadStrategies()}>Retry</button></div>}
          {operationError && <div className="error-banner" role="alert"><span>{operationError}</span></div>}

          <div className="workspace-grid">
            <section className="list-panel" aria-label="Strategies list">
              <div className="panel-head"><span>YOUR STRATEGIES</span><span>NAME</span></div>
              {loading ? <div className="state" role="status" aria-live="polite">Loading strategies…</div> : strategies.length === 0 && listError ? <div className="state" role="status" aria-live="polite">Strategies could not be loaded. Retry to check for saved strategies.</div> : strategies.length === 0 ? <div className="state empty" role="status" aria-live="polite"><div className="empty-icon" aria-hidden="true">⌁</div><strong>No strategies yet</strong><span>Create a strategy to start organizing your research.</span></div> : <ul className="strategy-list">{strategies.map((strategy) => <li key={strategy.id}><div className="strategy-icon" aria-hidden="true">⌁</div><div className="strategy-copy"><strong>{strategy.name}</strong><span>{strategy.description || "No description"}</span></div><span className="strategy-id">v{strategy.version} · #{strategy.id}</span><div className="strategy-actions"><button type="button" aria-label={`Edit ${strategy.name}`} disabled={saving || actionBusy || eligibilityImporting} onClick={() => editStrategy(strategy)}>Edit</button><button type="button" aria-label={`Duplicate ${strategy.name}`} disabled={saving || actionBusy || eligibilityImporting} onClick={() => void duplicateStrategy(strategy)}>Duplicate</button><button type="button" aria-label={`Archive ${strategy.name}`} disabled={saving || actionBusy || eligibilityImporting} onClick={() => void archiveStrategy(strategy)}>Archive</button></div></li>)}</ul>}
            </section>

            <section className="form-panel" aria-labelledby="strategy-form-heading">
              <div className="form-heading"><span className="plus" aria-hidden="true">{editingId === null ? "+" : "✎"}</span><div><h2 id="strategy-form-heading">{editingId === null ? "New strategy" : "Edit strategy"}</h2><p>Save research metadata and versioned configuration.</p></div></div>
              <form onSubmit={saveStrategy} onChange={() => {
                setStrategySaveStatus("");
                setOperationError("");
              }}>
                <label htmlFor="strategy-name">NAME <span>REQUIRED</span></label>
                <input id="strategy-name" value={name} onChange={(event) => setName(event.target.value)} maxLength={200} placeholder="e.g. Momentum rotation" required disabled={saving || actionBusy || eligibilityImporting} />
                <label htmlFor="strategy-description">DESCRIPTION <span>OPTIONAL</span></label>
                <textarea id="strategy-description" value={description} onChange={(event) => setDescription(event.target.value)} maxLength={2000} rows={3} placeholder="What are you researching?" disabled={saving || actionBusy || eligibilityImporting} />
                <label htmlFor="strategy-model">FIVE-SESSION RETURN MODEL <span>OPTIONAL</span></label>
                <select id="strategy-model" value={modelArtifactId} onChange={(event) => setModelArtifactId(event.target.value)} disabled={saving || actionBusy || eligibilityImporting || models === null}>
                  <option value="">Momentum baseline</option>
                  {modelArtifactId && (!selectedModel || !isBacktestEligibleModel(selectedModel)) && <option value={modelArtifactId} disabled={models !== null}>{models === null ? `Saved artifact (catalog not loaded) · ${modelArtifactId}` : `Unavailable artifact${selectedModel?.target === "absolute_five_session_open_to_open_return" ? ` · rights status ${selectedModel.rights_status}` : ""} · ${modelArtifactId}`}</option>}
                  {(models ?? []).filter(isBacktestEligibleModel).map((model) => <option key={model.artifact_id} value={model.artifact_id}>{model.artifact_id} · {model.model_type}{model.rights_status === "synthetic_only_not_market_evidence" ? " · synthetic only · not market evidence" : ""} · registry v{model.registry_version}</option>)}
                </select>
                {activeSection === "strategies" && models === null && !modelsError && <div className="config-help" role="status" aria-live="polite">Loading registered models…</div>}
                {modelsError && <div className="form-error" role="alert">{modelsError} <button type="button" className="market-button secondary" onClick={() => void loadModels()}>Retry model list</button></div>}
                <p className="config-help">Selected models use the exact registered artifact SHA-256. Model provenance is unverified; selection is explicit and does not follow the active model.</p>
                <button type="button" className="market-button secondary" onClick={() => void loadDefaultETFUniverse()} disabled={saving || actionBusy || eligibilityImporting}>Use QuantLab default ETF universe</button>
                {defaultUniverse && <div className="config-help"><p>{defaultUniverse.name} · {defaultUniverse.universe_id}. Membership starts no earlier than each issuer's inception date; required bars are checked for every requested and warm-up session and missing bars fail closed. This fixed curated set does not claim survivorship-free ETF history. {defaultUniverse.note}</p><details><summary>Review eligible instruments and issuer dates</summary><ul>{defaultUniverse.instruments.map(item => <li key={item.symbol}><a href={item.source_url} target="_blank" rel="noopener noreferrer">{item.symbol} · {item.name}</a> · from {item.inception_date}</li>)}</ul></details></div>}
                <label htmlFor="strategy-eligibility-csv">POINT-IN-TIME MEMBERSHIP CSV <span>SESSION, SYMBOL</span></label>
                <input id="strategy-eligibility-csv" type="file" accept=".csv,text/csv" onChange={importEligibilityCsv} aria-describedby="strategy-eligibility-help" disabled={saving || actionBusy || eligibilityImporting} />
                <p className="config-help" id="strategy-eligibility-help">Choose a CSV with exactly `session,symbol` columns. Each row adds one symbol for that ISO date. Import replaces the default universe or this draft’s membership map and keeps other configuration fields. The source is labeled “Operator supplied CSV”; provenance and complete point-in-time coverage are unverified. Include every requested and warm-up session needed by a backtest.</p>
                {eligibilityImporting && <div className="config-help" role="status" aria-live="polite">{eligibilityActivity || "Importing membership CSV…"}</div>}
                {eligibilityError && <div className="form-error" role="alert">{eligibilityError}</div>}
                {eligibilityPreview && <div className="config-help" role="status" aria-live="polite">
                  <p>Imported {Object.values(eligibilityPreview).reduce((count, symbols) => count + symbols.length, 0)} memberships across {Object.keys(eligibilityPreview).length} sessions into the unsaved draft.</p>
                  <details><summary>Review imported membership map</summary><pre>{JSON.stringify(eligibilityPreview, null, 2)}</pre></details>
                </div>}
                <label htmlFor="strategy-config">CONFIGURATION JSON <span>OBJECT</span></label>
                <textarea id="strategy-config" className="config-editor" value={configText} onChange={(event) => {
                  setConfigText(event.target.value);
                  setFormError("");
                  setEligibilityPreview(null);
                  setDefaultUniverse(null);
                  setEligibilityError("");
                }} rows={7} spellCheck={false} aria-invalid={Boolean(formError)} aria-describedby={formError ? "strategy-config-help strategy-config-error" : "strategy-config-help"} disabled={saving || actionBusy || eligibilityImporting} />
              <p className="config-help" id="strategy-config-help">Backtests snapshot this version and use either a versioned QuantLab default ETF universe or `eligibility_source` plus `eligible_symbols_by_session` for every requested and warm-up session. For mean-variance allocation, set `allocation_method`, positive `risk_aversion`, and nonnegative `turnover_penalty`; optional cash, symbol, and point-in-time sector limits are supported. <a href="#backtesting">Configure a backtest</a>.</p>
                {formError && <div id="strategy-config-error" className="form-error" role="alert">{formError}</div>}
                <div className="config-help" role="status" aria-live="polite">{strategySaveStatus}</div>
                <button className="submit" type="submit" disabled={saving || actionBusy || eligibilityImporting || !name.trim()}>{saving ? "Saving…" : editingId === null ? "Create strategy" : "Save changes"}<span>↗</span></button>
                {editingId !== null && <button className="cancel-edit" type="button" onClick={resetStrategyForm} disabled={saving || actionBusy || eligibilityImporting}>Cancel editing</button>}
              </form>
              <div className="form-foot">Strategies are saved to your research API.</div>
            </section>
          </div>
          <MarketDataPanel onDemoCreated={(strategy, start, end) => {
            ++strategyRequest.current;
            setStrategies(current => [...current.filter(item => item.id !== strategy.id), strategy]);
            setStrategiesLoaded(true);
            setLoading(false);
            setListError("");
            setOperationError("");
            setDemoBacktest({ strategyId: strategy.id, start, end });
          }} />
          <BacktestingPanel strategies={strategies} strategiesLoaded={strategiesLoaded} demoBacktest={demoBacktest} onCompleted={() => setBacktestRefreshKey(value => value + 1)} />
          <PortfolioPanel refreshKey={backtestRefreshKey} />
          <PaperTradingPanel strategies={strategies} />
          <ResearchModelsPanel />
          <SettingsPanel />
          <footer>TRADING RESEARCH <span>·</span> DATA FROM CONFIGURED API</footer>
        </div>
      </section>
    </main>
  );
}
