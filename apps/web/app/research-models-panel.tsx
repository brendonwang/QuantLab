"use client";

import { ChangeEvent, useCallback, useEffect, useState } from "react";
import { ActiveModel, api, Experiment, ImportedModel, RegisteredModel } from "./api-client";

function show(value: unknown) { return JSON.stringify(value, null, 2); }

export default function ResearchModelsPanel() {
  const [experiments, setExperiments] = useState<Experiment[]>([]);
  const [models, setModels] = useState<RegisteredModel[]>([]);
  const [active, setActive] = useState<ActiveModel[]>([]);
  const [imported, setImported] = useState<ImportedModel | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    setError("");
    try {
      const [runs, registered, activated] = await Promise.all([api.listExperiments(), api.listModels(), api.listActiveModels()]);
      setExperiments(runs); setModels(registered); setActive(activated);
    } catch (err) { setError(err instanceof Error ? err.message : "Could not load research models."); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { void refresh(); }, [refresh]);

  async function importBundle(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setError(""); setImported(null);
    if (file.size > 20 * 1024 * 1024) { setError("Model bundles must not exceed 20 MiB."); return; }
    setBusy(true);
    try { setImported(await api.importModel(await file.arrayBuffer())); }
    catch (err) { setError(err instanceof Error ? err.message : "Could not import model bundle."); }
    finally { setBusy(false); }
  }

  async function act(action: () => Promise<unknown>) {
    setBusy(true); setError("");
    try { await action(); await refresh(); }
    catch (err) { setError(err instanceof Error ? err.message : "Model action failed."); }
    finally { setBusy(false); }
  }

  return <section id="research-models" className="research-models-section" aria-labelledby="research-models-title">
    <div className="section-title"><div><span className="section-index">08</span><h2 id="research-models-title">Research / Models</h2></div><button type="button" className="bt-refresh" onClick={() => void refresh()}>Refresh</button></div>
    <p className="market-help">Experiments and imported model artifacts are unverified for provenance. Bundle integrity validation confirms file contents match the bundle digest; it does not verify who produced them or how.</p>
    {error && <p className="bt-error" role="alert">{error}</p>}
    <section className="bt-results bt-form" aria-label="Model bundle import"><h3>Import model bundle</h3><label htmlFor="model-bundle">MODEL BUNDLE (.zip)</label><input id="model-bundle" type="file" accept=".zip,application/zip,application/octet-stream" onChange={importBundle} disabled={busy} />
      {imported && <div className="bt-status" role="status"><strong>Content integrity validated · provenance unverified</strong><span>Artifact ID: <code>{imported.artifact_id}</code></span><span>Type / version: {imported.model_type} / {imported.model_version}</span><span>Target: {imported.target}</span><span>Training job: {imported.training_job_id}</span><span>Validation MSE: {imported.validation_mse}</span><details><summary>Feature schema</summary><pre>{show(imported.feature_columns)}</pre></details><button type="button" className="market-button" disabled={busy || models.some(model => model.artifact_id === imported.artifact_id)} onClick={() => void act(() => api.registerModel(imported.artifact_id))}>Register this artifact</button></div>}
    </section>
    <section className="bt-results" aria-label="Registered models"><h3>Registry</h3>{loading ? <p className="state">Loading models…</p> : models.length ? models.map(model => <article className="bt-status" key={model.artifact_id}><strong>{model.model_type} · registry v{model.registry_version} · Unverified</strong><span>Artifact ID: <code>{model.artifact_id}</code></span><span>Target: {model.target}</span><span>Bundle version: {model.bundle_version} · validation MSE {model.validation_mse}</span><details><summary>Feature schema</summary><pre>{show(model.feature_columns)}</pre></details><button type="button" className="market-button" disabled={busy || active.some(item => item.target === model.target && item.artifact_id === model.artifact_id)} onClick={() => void act(() => api.activateModel(model.artifact_id))}>Activate explicitly</button></article>) : <p className="state empty">No registered models.</p>}</section>
    <section className="bt-results" aria-label="Active models"><h3>Active models</h3>{active.length ? active.map(model => <div className="bt-status" key={model.target}><strong>{model.target} · active · Unverified</strong><span>Artifact ID: <code>{model.artifact_id}</code></span><span>{model.model_type} · bundle {model.bundle_version} · registry v{model.registry_version}</span></div>) : <p className="state empty">No active models.</p>}</section>
    <section className="bt-results" aria-label="Experiment history"><h3>Experiment history</h3>{loading ? <p className="state">Loading experiments…</p> : experiments.length ? experiments.map(run => <article className="bt-status" key={run.id}><strong>Experiment #{run.id} · {run.status} · Unverified</strong><span>{run.model} · {run.target} · created {new Date(run.created_at).toLocaleString()}</span><span>Train {run.train_start} – {run.train_end} · validation {run.validation_start} – {run.validation_end} · seed {run.seed}</span><span>Code revision: <code>{run.code_revision}</code> · shared core {run.shared_core_version}</span><span>Artifact ID: <code>{run.artifact_id ?? "Unavailable"}</code></span><span>Selected validation MSE: {run.selected_validation_mse ?? "Unavailable"}{run.failure_code ? ` · failure ${run.failure_code}` : ""}</span><details><summary>Model settings and trials</summary><pre>{show({ model_settings: run.model_settings, trials: run.trials })}</pre></details></article>) : <p className="state empty">No saved experiments.</p>}</section>
  </section>;
}
