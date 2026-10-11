"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { api, Strategy } from "./api-client";

export default function Home() {
  const [health, setHealth] = useState<"loading" | "online" | "offline">("loading");
  const [strategies, setStrategies] = useState<Strategy[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [saving, setSaving] = useState(false);
  const [activeSection, setActiveSection] = useState<"overview" | "strategies">("overview");

  useEffect(() => {
    const syncSection = () => setActiveSection(location.hash === "#strategies" ? "strategies" : "overview");
    syncSection();
    window.addEventListener("hashchange", syncSection);
    return () => window.removeEventListener("hashchange", syncSection);
  }, []);

  const loadStrategies = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      setStrategies(await api.listStrategies());
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load strategies.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    api.health().then(() => setHealth("online")).catch(() => setHealth("offline"));
    void loadStrategies();
  }, [loadStrategies]);

  async function createStrategy(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!name.trim()) return;
    setSaving(true);
    setError("");
    try {
      await api.createStrategy({
        name: name.trim(),
        description: description.trim() || undefined,
      });
      setName("");
      setDescription("");
      await loadStrategies();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create strategy.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <main className="shell">
      <aside className="sidebar">
        <a className="brand" href="#overview"><span className="brand-mark">T</span><span>TRADE<span className="muted">/LAB</span></span></a>
        <div className="nav-label">WORKSPACE</div>
        <nav aria-label="Main navigation">
          <a className={`nav-item${activeSection === "overview" ? " active" : ""}`} aria-current={activeSection === "overview" ? "location" : undefined} href="#overview"><span>▦</span> Overview</a>
          <a className={`nav-item${activeSection === "strategies" ? " active" : ""}`} aria-current={activeSection === "strategies" ? "location" : undefined} href="#strategies"><span>⌁</span> Strategies</a>
        </nav>
        <div className="sidebar-bottom"><div className="connection"><i className={health === "online" ? "dot good" : health === "offline" ? "dot bad" : "dot"} />API {health}</div><div className="version">RESEARCH ENVIRONMENT</div></div>
      </aside>

      <section className="main-pane" id="overview">
        <header className="topbar"><div className="mobile-brand">TRADE<span>/LAB</span></div><nav className="mobile-nav" aria-label="Mobile navigation"><a className={activeSection === "overview" ? "active" : ""} aria-current={activeSection === "overview" ? "location" : undefined} href="#overview">Overview</a><a className={activeSection === "strategies" ? "active" : ""} aria-current={activeSection === "strategies" ? "location" : undefined} href="#strategies">Strategies</a></nav><div className="breadcrumb">Workspace <b>/</b> Overview</div><div className="top-status"><i className={health === "online" ? "dot good" : health === "offline" ? "dot bad" : "dot"} />{health === "online" ? "Connected" : health === "offline" ? "API unavailable" : "Connecting"}</div></header>
        <div className="content">
          <div className="heading-row"><div><div className="eyebrow">RESEARCH WORKSPACE</div><h1>Overview</h1><p className="subtitle">Portfolio performance and research activity.</p></div><div className="date-chip">LOCAL <span>·</span> RESEARCH</div></div>

          <div className="section-title"><div><span className="section-index">01</span><h2>Portfolio</h2></div><span className="count">PERSISTED PERFORMANCE</span></div>
          <section className="dashboard-panel" aria-label="Portfolio performance">
            <div className="equity-empty"><strong>Portfolio results are not connected yet</strong><span>Persisted backtest and paper-trading results will populate the equity curve and risk metrics.</span><a href="#strategies">Create a strategy</a></div>
            <dl className="metrics-grid">
              {["Simulated portfolio value", "Total return", "Benchmark return", "Sharpe ratio", "Maximum drawdown", "Volatility"].map((metric) => <div key={metric}><dt>{metric}</dt><dd>—</dd></div>)}
            </dl>
          </section>

          <div className="section-title"><div><span className="section-index">02</span><h2>Activity</h2></div><span className="count">PERSISTED RECORDS</span></div>
          <section className="activity-grid" aria-label="Recent research and paper-trading activity">
            <div className="activity-item"><strong>Recent backtests</strong><span>Completed runs will appear when results are persisted.</span></div>
            <div className="activity-item"><strong>Model training</strong><span>Training history will appear when model bundles are saved.</span></div>
            <div className="activity-item"><strong>Active strategy</strong><span>Active selection is not available yet.</span></div>
            <div className="activity-item"><strong>Paper trading</strong><span>Paper-trading status is not available yet.</span></div>
            <div className="activity-item"><strong>Recent trades</strong><span>Trades will appear when paper trading is connected.</span></div>
            <div className="activity-item"><strong>Alerts</strong><span>Persisted alerts are not available yet.</span></div>
          </section>

          <div className="section-title" id="strategies"><div><span className="section-index">03</span><h2>Strategies</h2></div><span className="count">{loading ? "—" : String(strategies.length).padStart(2, "0")}</span></div>
          {error && <div className="error-banner" role="alert"><span>{error}</span><button onClick={() => void loadStrategies()}>Retry</button></div>}

          <div className="workspace-grid">
            <section className="list-panel" aria-label="Strategies list">
              <div className="panel-head"><span>YOUR STRATEGIES</span><span>NAME</span></div>
              {loading ? <div className="state">Loading strategies…</div> : strategies.length === 0 ? <div className="state empty"><div className="empty-icon">⌁</div><strong>No strategies yet</strong><span>Create a strategy to start organizing your research.</span></div> : <ul className="strategy-list">{strategies.map((strategy) => <li key={strategy.id}><div className="strategy-icon">⌁</div><div className="strategy-copy"><strong>{strategy.name}</strong><span>{strategy.description || "No description"}</span></div><span className="strategy-id">{strategy.id}</span></li>)}</ul>}
            </section>

            <section className="form-panel">
              <div className="form-heading"><span className="plus">+</span><div><h2>New strategy</h2><p>Add a research strategy to your workspace.</p></div></div>
              <form onSubmit={createStrategy}>
                <label htmlFor="strategy-name">NAME <span>REQUIRED</span></label>
                <input id="strategy-name" value={name} onChange={(event) => setName(event.target.value)} maxLength={200} placeholder="e.g. Momentum rotation" required />
                <label htmlFor="strategy-description">DESCRIPTION <span>OPTIONAL</span></label>
                <textarea id="strategy-description" value={description} onChange={(event) => setDescription(event.target.value)} maxLength={2000} rows={3} placeholder="What are you researching?" />
                <button className="submit" type="submit" disabled={saving || !name.trim()}>{saving ? "Creating…" : "Create strategy"}<span>↗</span></button>
              </form>
              <div className="form-foot">Strategies are saved to your research API.</div>
            </section>
          </div>
          <footer>TRADING RESEARCH <span>·</span> DATA FROM CONFIGURED API</footer>
        </div>
      </section>
    </main>
  );
}
