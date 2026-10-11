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
          <div className="heading-row"><div><div className="eyebrow">RESEARCH WORKSPACE</div><h1>Overview</h1><p className="subtitle">Manage and inspect your research strategies.</p></div><div className="date-chip">LIVE DATA <span>·</span> API</div></div>

          <div className="section-title" id="strategies"><div><span className="section-index">01</span><h2>Strategies</h2></div><span className="count">{loading ? "—" : String(strategies.length).padStart(2, "0")}</span></div>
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
