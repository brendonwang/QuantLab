"use client";

import { ChangeEvent, useCallback, useEffect, useRef, useState } from "react";
import { ActiveModel, api, DefaultETFEligibility, EligibilityAvailability, Experiment, FeatureAvailability, ImportedModel, ImportedModelComparison, ImportedTrainingResult, ModelComparisonLicenseReview, ModelImportance, ModelInference, RegisteredModel, RightsDisplayStatus, TrainingDatasetManifest, TrainingResultAvailability } from "./api-client";
import { hasInvalidInferenceSymbols } from "./inference-symbols.mjs";
import { hasInvalidInferenceSource } from "./inference-source.mjs";
import { parseDatasetManifestBytes } from "./training-dataset-manifest.mjs";
import { manifestProviderLabel } from "./training-result-provider.mjs";
import SectionHeading from "./section-heading";

function show(value: unknown) { return JSON.stringify(value, null, 2); }
function diagnostic(value: number) { return value.toPrecision(6); }
function rightsReviewNote(status: RightsDisplayStatus | null | undefined) {
  if (status === "incomplete") return "Rights review incomplete; derived metrics are hidden.";
  if (status === "nonaffirmative") return "Rights review does not affirm local use; derived metrics are hidden.";
  if (status === "synthetic_only_not_market_evidence") return "Generated synthetic diagnostics only; not market evidence.";
  return status === "affirmative" ? "Rights review affirmative; provenance remains unverified." : "Rights status unavailable.";
}
function localModelUseAllowed(status: RightsDisplayStatus | null | undefined) {
  return status === "affirmative" || status === "synthetic_only_not_market_evidence";
}

function validationMetric(value: number | null, status: RightsDisplayStatus | null | undefined) {
  if (!localModelUseAllowed(status)) return status === "incomplete" || status === "nonaffirmative"
    ? `Withheld because the rights review is ${status}.`
    : "Withheld because rights status is unavailable.";
  if (value !== null) return `${value} · unverified diagnostic`;
  return "Unavailable.";
}
function availabilityLabel(availability: TrainingResultAvailability | undefined, missing = "not recorded") {
  if (!availability) return `Availability: unknown · ${missing}`;
  if (availability.status === "reconstructed_assumption") return `Availability: reconstructed assumption · ${availability.assumption}`;
  if (availability.status === "unavailable") return "Availability: unavailable · synthetic data has no provider availability";
  return `Availability: unknown · ${availability.basis === "legacy_manifest_without_declaration" ? "legacy manifest without declaration" : "provider publication unverified"}`;
}
function featureAvailabilityLabel(availability: FeatureAvailability | undefined) {
  if (!availability) return "Feature availability: not recorded.";
  const cutoff = `Signal cutoff: XNYS close + ${availability.signal_cutoff_minutes_after_close} minutes.`;
  if (availability.mode === "observed_receipt") return `Bar features: observed receipt history · ${cutoff} History SHA-256 ${availability.history_sha256}. Eligibility remains a separate input.`;
  if (availability.mode === "reconstructed_snapshot") return `Bar features: reconstructed from a current snapshot · ${cutoff} Historical receipt availability is unverified.`;
  return "Bar features: generated synthetic data · not market evidence.";
}
function eligibilityAvailabilityLabel(availability: EligibilityAvailability | undefined) {
  if (!availability) return "Eligibility availability: not recorded.";
  if (availability.mode === "synthetic") return "Eligibility: generated per synthetic session · not market evidence.";
  return "Eligibility: reconstructed from the current manifest snapshot · historical point-in-time availability is unverified.";
}
function researchDataEmptyState(hasLoadedData: boolean, loadError: string, emptyMessage: string) {
  return !hasLoadedData && loadError
    ? <p className="state">Unavailable until the first successful refresh.</p>
    : <p className="state empty">{emptyMessage}</p>;
}

const trainingFeatures = ["momentum_5", "momentum_20", "momentum_60", "short_term_reversal", "volatility_20", "atr_14", "moving_average_distance_20", "relative_volume_20", "dollar_volume", "market_relative_strength_20", "spy_momentum_20", "spy_momentum_60", "spy_ma_200_distance", "momentum_5_percentile_rank", "momentum_20_percentile_rank", "momentum_60_percentile_rank"];
const tiingoTrainingRetrieval = "Tiingo adjusted daily OHLCV from immutable Parquet inputs; no live retrieval or provider credential.";
const alpacaTrainingRetrieval = "Alpaca adjusted daily OHLCV from immutable Parquet inputs; no live retrieval or provider credential.";
const outputSchema = { format: "quantlab-training-result-v2", required: ["job_id", "model_type", "settings", "train_rows", "validation_rows", "validation_mse", "model_bundle_sha256", "dataset_manifest_sha256", "input_files_sha256", "feature_availability"] };
function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (value && typeof value === "object") return `{${Object.entries(value).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0).map(([key, item]) => `${JSON.stringify(key)}:${canonicalJson(item)}`).join(",")}}`;
  return JSON.stringify(value) ?? "null";
}
function canonicalManifestJson(value: unknown): string {
  return `${canonicalJson(value).replace(/[\u0080-\uffff]/g, character => `\\u${character.charCodeAt(0).toString(16).padStart(4, "0")}`)}\n`;
}
function sessionDate(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(date.valueOf()) && date.toISOString().slice(0, 10) === value && date.getUTCDay() !== 0 && date.getUTCDay() !== 6;
}
function calendarDate(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(date.valueOf()) && date.toISOString().slice(0, 10) === value && date <= new Date(new Date().toISOString().slice(0, 10));
}
const legacyRightsReviewFields = ["cloud_processing_allowed", "derived_artifacts_allowed", "provider_plan", "reviewed_on", "source_retention_allowed", "terms_url"];
const version2RightsReviewFields = [...legacyRightsReviewFields, "personal_research_allowed", "local_visualization_allowed", "redistribution_allowed", "rights_review_version"];
function exactKeys(value: object, fields: string[], optionalFields: string[] = []) {
  return Object.keys(value).sort().join(",") === [...fields, ...optionalFields.filter(field => field in value)].sort().join(",");
}
function isValidManifestAvailability(value: unknown, synthetic: boolean) {
  if (value === undefined) return true;
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const availability = value as Record<string, unknown>;
  if (synthetic) return exactKeys(availability, ["basis", "status"]) && availability.status === "unavailable" && availability.basis === "synthetic_data_has_no_provider_availability";
  if (exactKeys(availability, ["basis", "status"]) && availability.status === "unknown" && availability.basis === "provider_publication_unverified") return true;
  return exactKeys(availability, ["assumption", "basis", "status"])
    && availability.status === "reconstructed_assumption"
    && availability.basis === "caller_supplied_assumption"
    && typeof availability.assumption === "string"
    && Boolean(availability.assumption.trim())
    && availability.assumption.length <= 256
    && !/[\r\n]/.test(availability.assumption);
}
function isStrictDatasetRightsReview(value: unknown): value is ModelComparisonLicenseReview {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const review = value as Record<string, unknown>;
  if (exactKeys(review, legacyRightsReviewFields)) {
    return ["source_retention_allowed", "derived_artifacts_allowed", "cloud_processing_allowed"]
      .every(key => typeof review[key] === "boolean");
  }
  return exactKeys(review, version2RightsReviewFields)
    && typeof review.rights_review_version === "number"
    && Number.isSafeInteger(review.rights_review_version)
    && review.rights_review_version === 2
    && ["source_retention_allowed", "derived_artifacts_allowed", "cloud_processing_allowed", "personal_research_allowed", "local_visualization_allowed", "redistribution_allowed"]
      .every(key => typeof review[key] === "boolean");
}
function rightsReviewValue(value: boolean | undefined) {
  if (value === true) return "yes in operator review (unverified)";
  if (value === false) return "no in operator review (unverified)";
  return "unknown (not recorded)";
}
function modelComparisonRightsSummary(review: ModelComparisonLicenseReview) {
  const scopes: [string, boolean | undefined][] = [
    ["Source retention", review.source_retention_allowed],
    ["Derived artifacts", review.derived_artifacts_allowed],
    ["Cloud processing", review.cloud_processing_allowed],
  ];
  if (review.rights_review_version === 2) {
    scopes.push(
      ["Personal research", review.personal_research_allowed],
      ["Local visualization", review.local_visualization_allowed],
      ["Redistribution", review.redistribution_allowed],
    );
  }
  return scopes.map(([scope, value]) => `${scope}: ${rightsReviewValue(value)}`).join(" · ");
}
function modelComparisonRightsNote(review: ModelComparisonLicenseReview) {
  if (review.rights_review_version === 2) {
    return "Unverified operator attestation; these values do not independently confirm provider entitlements.";
  }
  if (review.rights_review_version === undefined) {
    return "Legacy rights review v1 is incomplete: personal research, local visualization, and redistribution were not recorded and remain unknown.";
  }
  return "Unrecognized rights review version; personal research, local visualization, and redistribution remain unknown.";
}
function isSyntheticModelComparison(report: NonNullable<ImportedModelComparison["report"]>): report is Extract<NonNullable<ImportedModelComparison["report"]>, { format: "quantlab-model-comparison-synthetic-v1" | "quantlab-model-comparison-synthetic-v2" }> {
  return report.format === "quantlab-model-comparison-synthetic-v1"
    || report.format === "quantlab-model-comparison-synthetic-v2";
}
async function sha256(bytes: ArrayBuffer): Promise<string> {
  return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)), byte => byte.toString(16).padStart(2, "0")).join("");
}
async function makeTrainingJob(manifestFile: File, fields: { jobId: string; developmentStart: string; developmentEnd: string; holdoutStart: string; holdoutEnd: string; trainStart: string; trainEnd: string; validationStart: string; validationEnd: string; seed: string; model: string; alpha: string; learningRate: string; numLeaves: string; rounds: string }): Promise<string> {
  if (manifestFile.size === 0 || manifestFile.size > 64 * 1024) throw new Error("Dataset manifests must be nonempty and no larger than 64 KiB.");
  const bytes = await manifestFile.arrayBuffer();
  const manifest = parseDatasetManifestBytes(bytes) as TrainingDatasetManifest;
  const isSynthetic = manifest?.format === "quantlab-synthetic-training-dataset-v1" && manifest.provider === "synthetic"
    && exactKeys(manifest, ["eligibility_source", "files", "format", "generator", "provider"], ["availability"])
    && manifest.eligibility_source === "all non-benchmark generated symbols per session"
    && manifest.generator !== null && typeof manifest.generator === "object" && !Array.isArray(manifest.generator)
    && Object.keys(manifest.generator).sort().join(",") === "eligibility_policy,name,seed,sessions,symbols"
    && manifest.generator.name === "quantlab_core.synthetic_daily_bars"
    && Number.isSafeInteger(manifest.generator.seed)
    && manifest.generator.eligibility_policy === "all_non_benchmark_symbols_each_session"
    && Array.isArray(manifest.generator.symbols) && manifest.generator.symbols.length >= 2
    && manifest.generator.symbols.includes("SPY") && manifest.generator.symbols.every(symbol => typeof symbol === "string" && /^[A-Z][A-Z0-9.-]{0,9}$/.test(symbol))
    && [...manifest.generator.symbols].sort().join(",") === manifest.generator.symbols.join(",")
    && new Set(manifest.generator.symbols).size === manifest.generator.symbols.length
    && Array.isArray(manifest.generator.sessions) && manifest.generator.sessions.length > 0
    && manifest.generator.sessions.every(session => typeof session === "string" && sessionDate(session))
    && [...manifest.generator.sessions].sort().join(",") === manifest.generator.sessions.join(",")
    && new Set(manifest.generator.sessions).size === manifest.generator.sessions.length;
  const review = "license_review" in manifest ? manifest.license_review : undefined;
  let validTerms = false;
  try {
    const url = new URL(review?.terms_url ?? "");
    const alpacaTermsHost = url.hostname === "alpaca.markets" || url.hostname.endsWith(".alpaca.markets");
    validTerms = url.protocol === "https:" && Boolean(url.hostname) && !url.username && !url.password && (manifest?.format !== "quantlab-training-dataset-v3" || alpacaTermsHost);
  } catch {}
  const isTiingo = manifest?.format === "quantlab-training-dataset-v2" && typeof manifest.provider === "string" && manifest.provider.toLowerCase() === "tiingo";
  const isAlpaca = manifest?.format === "quantlab-training-dataset-v3" && manifest.provider === "Alpaca"
    && exactKeys(manifest, ["eligibility_source", "files", "format", "license_review", "market_data", "provider"], ["availability"])
    && manifest.market_data !== null && typeof manifest.market_data === "object" && !Array.isArray(manifest.market_data)
    && Object.keys(manifest.market_data).sort().join(",") === "adjustment,feed"
    && ["iex", "otc", "sip", "boats"].includes(manifest.market_data.feed) && manifest.market_data.adjustment === "all";
  if (!manifest || !(isTiingo || isAlpaca || isSynthetic) || (isTiingo && !exactKeys(manifest, ["eligibility_source", "files", "format", "license_review", "provider"], ["availability"])) || !isValidManifestAvailability(manifest.availability, isSynthetic) || (!isSynthetic && (typeof manifest.eligibility_source !== "string" || !manifest.eligibility_source.trim() || manifest.eligibility_source.length > 256)) || !manifest.files || Array.isArray(manifest.files) || Object.keys(manifest.files).sort().join(",") !== "bars.parquet,eligibility.parquet" || Object.values(manifest.files).some(value => typeof value !== "string" || !/^[0-9a-f]{64}$/.test(value)) || (!isSynthetic && (!review || !isStrictDatasetRightsReview(review) || review.rights_review_version !== 2 || review.personal_research_allowed !== true || typeof review.provider_plan !== "string" || !review.provider_plan.trim() || review.provider_plan.length > 256 || !validTerms || !calendarDate(review.reviewed_on ?? "") || review.source_retention_allowed !== true || review.derived_artifacts_allowed !== true || review.cloud_processing_allowed !== true))) throw new Error("Choose a valid strict synthetic manifest or a Tiingo v2/Alpaca v3 manifest with file digests, a v2 rights review, and affirmative personal-research, retention, derived-artifact, and cloud-processing attestations.");
  const dateKeys = ["developmentStart", "developmentEnd", "holdoutStart", "holdoutEnd", "trainStart", "trainEnd", "validationStart", "validationEnd"] as const;
  const dates = dateKeys.map(key => fields[key]);
  if (dates.some(value => !sessionDate(value)) || !(fields.developmentStart < fields.developmentEnd && fields.developmentEnd < fields.holdoutStart && fields.holdoutStart < fields.holdoutEnd && fields.developmentStart <= fields.trainStart && fields.trainStart < fields.trainEnd && fields.trainEnd < fields.validationStart && fields.validationStart < fields.validationEnd && fields.validationEnd <= fields.developmentEnd)) throw new Error("Use chronological weekday dates, with train and validation inside development and final holdout after development.");
  const seed = Number(fields.seed);
  if (!/^\d+$/.test(fields.seed) || !Number.isSafeInteger(seed) || seed > 4294967295) throw new Error("Seed must be an integer from 0 to 4294967295.");
  const model = fields.model === "ridge" ? { type: "ridge" as const, alpha: Number(fields.alpha) } : { type: "lightgbm" as const, learning_rate: Number(fields.learningRate), num_leaves: Number(fields.numLeaves), num_boost_round: Number(fields.rounds) };
  if (model.type === "ridge" && (!Number.isFinite(model.alpha) || model.alpha <= 0)) throw new Error("Ridge alpha must be finite and greater than zero.");
  if (model.type === "lightgbm" && (!Number.isFinite(model.learning_rate) || model.learning_rate <= 0 || model.learning_rate > 1 || !Number.isInteger(model.num_leaves) || model.num_leaves < 2 || model.num_leaves > 255 || !Number.isInteger(model.num_boost_round) || model.num_boost_round < 1 || model.num_boost_round > 1000)) throw new Error("LightGBM settings are outside supported bounds.");
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(fields.jobId)) throw new Error("Job ID must use 1–128 letters, numbers, dots, underscores, or hyphens.");
  const job = {
    format: "quantlab-training-job-v1", job_id: fields.jobId,
    strategy: { name: "momentum_baseline", market_symbol: "SPY" }, features: trainingFeatures,
    target: { name: "absolute_five_session_open_to_open_return", horizon_sessions: 5, entry: "next_open", exit: "open_after_five_sessions" },
    dataset: { provider: isSynthetic ? "synthetic" : isAlpaca ? "alpaca" : "tiingo", manifest_sha256: await sha256(await new Blob([canonicalManifestJson(manifest)]).arrayBuffer()), retrieval: isSynthetic ? "Generated synthetic feature rows and targets for an ephemeral smoke artifact; no external data provider, market-data license, or provider credential." : isAlpaca ? alpacaTrainingRetrieval : tiingoTrainingRetrieval, ...(isAlpaca ? { market_data: manifest.market_data } : {}), development_start: fields.developmentStart, development_end: fields.developmentEnd, holdout_start: fields.holdoutStart, holdout_end: fields.holdoutEnd, signal_cutoff_minutes_after_close: 0 },
    split: { train_start: fields.trainStart, train_end: fields.trainEnd, validation_start: fields.validationStart, validation_end: fields.validationEnd, purge_sessions: 6 },
    seed, model, output_schema: outputSchema,
  };
  return `${canonicalJson(job)}\n`;
}

export default function ResearchModelsPanel() {
  const [experiments, setExperiments] = useState<Experiment[]>([]);
  const [models, setModels] = useState<RegisteredModel[]>([]);
  const [importance, setImportance] = useState<Record<string, ModelImportance | "loading" | "error">>({});
  const [active, setActive] = useState<ActiveModel[]>([]);
  const [comparisonReports, setComparisonReports] = useState<ImportedModelComparison[]>([]);
  const [trainingResults, setTrainingResults] = useState<ImportedTrainingResult[]>([]);
  const [imported, setImported] = useState<ImportedModel | null>(null);
  const [error, setError] = useState("");
  const [actionNotice, setActionNotice] = useState("");
  const [loadError, setLoadError] = useState("");
  const [hasLoadedData, setHasLoadedData] = useState(false);
  const [loading, setLoading] = useState(true);
  const refreshId = useRef(0);
  const modelCatalogRef = useRef<RegisteredModel[]>([]);
  const [busy, setBusy] = useState(false);
  const [datasetManifest, setDatasetManifest] = useState<File | null>(null);
  const [trainingResultManifest, setTrainingResultManifest] = useState<File | null>(null);
  const [registeredTrainingResultManifestSha, setRegisteredTrainingResultManifestSha] = useState("");
  const [registeredTrainingResultManifestAvailability, setRegisteredTrainingResultManifestAvailability] = useState<TrainingResultAvailability | undefined>();
  const [searchExperimentId, setSearchExperimentId] = useState("");
  const [syntheticSearchExperimentId, setSyntheticSearchExperimentId] = useState("");
  const [inferenceArtifactId, setInferenceArtifactId] = useState("");
  const [inferenceDate, setInferenceDate] = useState("");
  const [inferenceAvailabilityPolicy, setInferenceAvailabilityPolicy] = useState<"observed_receipt" | "reconstructed_assumption">("reconstructed_assumption");
  const [inferenceCutoffTime, setInferenceCutoffTime] = useState("19:00");
  const [inferenceSymbols, setInferenceSymbols] = useState("");
  const [eligibilitySource, setEligibilitySource] = useState("");
  const [inference, setInference] = useState<ModelInference | null>(null);
  const [inferenceError, setInferenceError] = useState("");
  const [inferenceBusy, setInferenceBusy] = useState(false);
  const [universeBusy, setUniverseBusy] = useState(false);
  const [universeNotice, setUniverseNotice] = useState("");
  const [defaultETFEligibility, setDefaultETFEligibility] = useState<DefaultETFEligibility | null>(null);
  const [jobFields, setJobFields] = useState({ jobId: "quantlab-job", developmentStart: "", developmentEnd: "", holdoutStart: "", holdoutEnd: "", trainStart: "", trainEnd: "", validationStart: "", validationEnd: "", seed: "42", model: "ridge", alpha: "1", learningRate: "0.05", numLeaves: "31", rounds: "100" });

  async function exportTrainingJob() {
    setError("");
    try {
      if (!datasetManifest) throw new Error("Select a dataset manifest JSON file.");
      setBusy(true);
      const json = await makeTrainingJob(datasetManifest, jobFields);
      await api.validateTrainingJob(json);
      const manifest = parseDatasetManifestBytes(await datasetManifest.arrayBuffer()) as TrainingDatasetManifest;
      const registered = await api.registerTrainingDatasetManifest(manifest);
      if (registered.sha256 !== JSON.parse(json).dataset.manifest_sha256) throw new Error("Registered manifest hash does not match the training job.");
      const url = URL.createObjectURL(new Blob([json], { type: "application/json" }));
      const anchor = document.createElement("a"); anchor.href = url; anchor.download = "training-job.json"; anchor.click(); setTimeout(() => URL.revokeObjectURL(url), 0);
    } catch (err) { setError(err instanceof Error ? err.message : "Could not create training job."); }
    finally { setBusy(false); }
  }

  function field(label: string, name: keyof typeof jobFields, type = "text") {
    return <label>{label}<input type={type} value={jobFields[name]} onChange={event => setJobFields(current => ({ ...current, [name]: event.target.value }))} /></label>;
  }

  const refresh = useCallback(async () => {
    const requestId = ++refreshId.current;
    setLoading(true);
    setError("");
    setActionNotice("");
    setLoadError("");
    try {
      const [runs, registered, activated, comparisons, importedResults] = await Promise.all([api.listExperiments(), api.listModels(), api.listActiveModels(), api.listModelComparisons(), api.listTrainingResults()]);
      if (requestId !== refreshId.current) return false;
      modelCatalogRef.current = registered;
      setInference(current => current && !localModelUseAllowed(registered.find(model => model.artifact_id === current.artifact_id)?.rights_status) ? null : current);
      setExperiments(runs); setModels(registered); setActive(activated); setComparisonReports(comparisons.reports); setTrainingResults(importedResults);
      setHasLoadedData(true);
      return true;
    } catch (err) { if (requestId === refreshId.current) setLoadError(err instanceof Error ? err.message : "Could not load research models."); return false; }
    finally { if (requestId === refreshId.current) setLoading(false); }
  }, []);
  useEffect(() => { void refresh(); return () => { refreshId.current++; }; }, [refresh]);
  const hpoSourceArtifacts = new Set(
    trainingResults
      .filter(result => result.data_provider === "tiingo" || result.data_provider === "alpaca")
      .map(result => result.artifact_id),
  );
  const syntheticHpoSourceArtifacts = new Set(
    trainingResults
      .filter(result => result.data_provider === "synthetic")
      .map(result => result.artifact_id),
  );
  const trainingResultProviders = new Map(
    trainingResults.map(result => [result.artifact_id, result.data_provider]),
  );

  async function importBundle(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setError(""); setActionNotice(""); setImported(null);
    if (file.size === 0 || file.size > 20 * 1024 * 1024) { setError("Model bundles must be nonempty and no larger than 20 MiB."); return; }
    setBusy(true);
    try { setImported(await api.importModel(await file.arrayBuffer())); }
    catch (err) { setError(err instanceof Error ? err.message : "Could not import model bundle."); }
    finally { setBusy(false); }
  }

  async function importSyntheticSmokeArchive(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setError(""); setActionNotice(""); setImported(null);
    if (file.size === 0 || file.size > 20 * 1024 * 1024) {
      setError("Synthetic model smoke archives must be nonempty and no larger than 20 MiB.");
      return;
    }
    setBusy(true);
    try {
      const importedArchive = await api.importSyntheticModelSmokeArchive(await file.arrayBuffer());
      setImported(importedArchive.model);
      const refreshed = await refresh();
      setImported(importedArchive.model);
      setActionNotice(refreshed
        ? "Synthetic model and training result imported. Integrity checked; provenance unverified; model registration and activation remain explicit."
        : "Synthetic model and training result imported. Refresh failed; use Refresh to verify the latest state. Model registration and activation remain explicit.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not import synthetic model smoke archive.");
    } finally { setBusy(false); }
  }

  async function importTrainingResult(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setError("");
    if (file.size === 0 || file.size > 64 * 1024) { setError("Training results must be nonempty and no larger than 64 KiB."); return; }
    setBusy(true);
    try { await api.importTrainingResult(await file.arrayBuffer()); await refresh(); }
    catch (err) { setError(err instanceof Error ? err.message : "Could not import training result."); }
    finally { setBusy(false); }
  }

  async function registerTrainingResultManifest() {
    setError("");
    if (!trainingResultManifest) { setError("Select the dataset manifest from the same Colab training run."); return; }
    if (trainingResultManifest.size === 0 || trainingResultManifest.size > 64 * 1024) { setError("Dataset manifests must be nonempty and no larger than 64 KiB."); return; }
    setBusy(true);
    try {
      const manifest = parseDatasetManifestBytes(await trainingResultManifest.arrayBuffer()) as TrainingDatasetManifest;
      if (!isValidManifestAvailability(manifest.availability, manifest.provider === "synthetic")) throw new Error("Dataset manifest availability declaration is invalid.");
      const registered = await api.registerTrainingDatasetManifest(manifest);
      setRegisteredTrainingResultManifestSha(registered.sha256);
      setRegisteredTrainingResultManifestAvailability(manifest.availability);
    }
    catch (err) { setError(err instanceof Error ? err.message : "Could not register dataset manifest."); }
    finally { setBusy(false); }
  }

  async function importHyperparameterSearch(event: ChangeEvent<HTMLInputElement>, sourceId: string) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setError("");
    if (!sourceId) { setError("Choose the registered training run that produced this search report."); return; }
    if (file.size === 0 || file.size > 64 * 1024) { setError("Search reports must be nonempty and no larger than 64 KiB."); return; }
    setBusy(true);
    try { await api.importHyperparameterSearch(Number(sourceId), await file.arrayBuffer()); await refresh(); }
    catch (err) { setError(err instanceof Error ? err.message : "Could not import hyperparameter search report."); }
    finally { setBusy(false); }
  }

  async function importComparison(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setError("");
    if (file.size === 0 || file.size > 128 * 1024) { setError("Comparison reports must be nonempty and no larger than 128 KiB."); return; }
    setBusy(true);
    try { await api.importModelComparison(await file.arrayBuffer()); await refresh(); }
    catch (err) { setError(err instanceof Error ? err.message : "Could not import comparison report."); }
    finally { setBusy(false); }
  }

  async function act(action: () => Promise<unknown>, success: string) {
    setBusy(true); setError(""); setActionNotice("");
    try { await action(); const refreshed = await refresh(); setActionNotice(refreshed ? success : `${success} Refresh failed; use Refresh to verify the latest model state.`); }
    catch (err) { setError(err instanceof Error ? err.message : "Model action failed."); }
    finally { setBusy(false); }
  }

  async function loadImportance(artifactId: string) {
    if (importance[artifactId] === "loading") return;
    setImportance(current => ({ ...current, [artifactId]: "loading" }));
    try {
      const result = await api.modelImportance(artifactId);
      setImportance(current => ({ ...current, [artifactId]: result }));
    }
    catch { setImportance(current => ({ ...current, [artifactId]: "error" })); }
  }

  async function loadDefaultETFEligibility() {
    if (!inferenceDate || inferenceBusy || universeBusy) {
      if (!inferenceDate) setInferenceError("Choose a signal session before loading the default ETF universe.");
      return;
    }
    setInferenceError("");
    setUniverseNotice("");
    setUniverseBusy(true);
    try {
      const eligibility = await api.getDefaultETFEligibility(inferenceDate);
      if (eligibility.universe_id !== "core-etfs-v1" || eligibility.version !== 1
        || eligibility.as_of !== inferenceDate
        || !Array.isArray(eligibility.symbols) || eligibility.symbols.length < 1
        || eligibility.symbols.length > 500 || eligibility.symbols.some(symbol => typeof symbol !== "string")
        || hasInvalidInferenceSymbols(eligibility.symbols)
        || typeof eligibility.eligibility_source !== "string"
        || hasInvalidInferenceSource(eligibility.eligibility_source)) {
        throw new Error("No valid default ETF membership is available for this signal session.");
      }
      setInference(null);
      setInferenceSymbols(eligibility.symbols.join(", "));
      setEligibilitySource(eligibility.eligibility_source);
      setDefaultETFEligibility(eligibility);
      setUniverseNotice(`Loaded ${eligibility.symbols.length} eligible symbols for ${eligibility.as_of}. Missing data bars still block inference.`);
    } catch (err) {
      setInferenceError(err instanceof Error ? err.message : "Could not load the default ETF universe.");
    } finally {
      setUniverseBusy(false);
    }
  }

  async function runInference() {
    setInferenceError(""); setInference(null);
    const symbols = inferenceSymbols.split(/[\s,]+/).filter(Boolean);
    if (!inferenceArtifactId || !inferenceDate || hasInvalidInferenceSource(eligibilitySource.trim()) || symbols.length === 0 || symbols.length > 500) {
      setInferenceError("Choose a registered model, signal date, eligibility source, and 1–500 eligible symbols.");
      return;
    }
    if (hasInvalidInferenceSymbols(symbols)) {
      setInferenceError("Eligible symbols must be unique valid ASCII tickers using letters, numbers, dots, or hyphens.");
      return;
    }
    if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(inferenceCutoffTime) || inferenceCutoffTime < "16:00") {
      setInferenceError("Signal cutoff must be a valid New York time at or after 16:00.");
      return;
    }
    setInferenceBusy(true);
    try {
      const selectedDefaultUniverse = defaultETFEligibility
        && defaultETFEligibility.as_of === inferenceDate
        && defaultETFEligibility.eligibility_source === eligibilitySource.trim()
        && defaultETFEligibility.symbols.length === symbols.length
        && defaultETFEligibility.symbols.every((symbol, index) => symbol === symbols[index])
        ? defaultETFEligibility
        : null;
      const availability = { availability_policy: inferenceAvailabilityPolicy, signal_cutoff_time: inferenceCutoffTime };
      const request = selectedDefaultUniverse
        ? { as_of: inferenceDate, universe_id: selectedDefaultUniverse.universe_id, universe_version: selectedDefaultUniverse.version, ...availability }
        : { as_of: inferenceDate, eligible_symbols: symbols, eligibility_source: eligibilitySource.trim(), ...availability };
      const result = await api.predictWithModel(inferenceArtifactId, request);
      if (result.artifact_id !== inferenceArtifactId || !localModelUseAllowed(modelCatalogRef.current.find(model => model.artifact_id === inferenceArtifactId)?.rights_status)) {
        setInferenceError("The selected model is no longer available for local inference.");
        return;
      }
      setInference(result);
    } catch (err) {
      setInferenceError(err instanceof Error ? err.message : "Could not run local inference.");
    } finally {
      setInferenceBusy(false);
    }
  }

  function clearInference() {
    setInference(null);
    setInferenceError("");
  }

  const providerExperiments = experiments.filter(run => run.data_status !== "synthetic_only_not_market_evidence");
  const syntheticExperiments = experiments.filter(run => run.data_status === "synthetic_only_not_market_evidence");
  const experimentCard = (run: Experiment) => <article className="bt-status" key={run.id}><strong>{run.data_status === "synthetic_only_not_market_evidence" ? "Generated synthetic diagnostic · not market evidence" : `Experiment #${run.id} · ${run.status} · Unverified`}</strong><span>{run.model} · {run.target} · created {new Date(run.created_at).toLocaleString()}</span><span>{rightsReviewNote(run.rights_status)}</span><span>Train {run.train_start} – {run.train_end} · validation {run.validation_start} – {run.validation_end} · seed {run.seed}</span><span>Code revision: <code>{run.code_revision}</code> · shared core {run.shared_core_version}</span><span>Training job SHA-256: <code>{run.training_job_sha256 ?? "Unavailable"}</code></span><span>Artifact ID: <code>{run.artifact_id ?? "Unavailable"}</code></span><span>Selected validation MSE: {validationMetric(run.selected_validation_mse, run.rights_status)}{run.failure_code ? ` · failure ${run.failure_code}` : ""}</span><details><summary>Model settings and trials</summary><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{show({ model_settings: run.model_settings, trials: run.trials })}</pre></details></article>;

  return <>
    <p style={{ position: "absolute", width: 1, height: 1, padding: 0, margin: -1, overflow: "hidden", clip: "rect(0, 0, 0, 0)", whiteSpace: "nowrap", border: 0 }} role="status" aria-live="polite" aria-atomic="true">{loading ? "Refreshing Research / Models data." : loadError ? "Research / Models refresh failed." : hasLoadedData ? "Research / Models data refreshed." : ""}</p>
    <section id="research-models" className="research-models-section" aria-labelledby="research-models-title" aria-busy={loading}>
    <SectionHeading index="08" title="Research / Models" titleId="research-models-title" aside={<button type="button" className="bt-refresh" disabled={loading} onClick={() => void refresh()}>Refresh</button>} />
    <p className="market-help">Experiments and imported model artifacts are unverified for provenance. Bundle integrity validation confirms file contents match the bundle digest; it does not verify who produced them or how.</p>
    {loadError && <p className="bt-error" role="alert">{loadError} {hasLoadedData ? "Showing the last successful snapshot; it may be stale." : "No research data has been loaded yet."}</p>}
    {error && <p className="bt-error" role="alert">{error}</p>}
    {actionNotice && <p className="bt-status" role="status" aria-live="polite" aria-atomic="true">{actionNotice}</p>}
    <section className="bt-results bt-form" aria-label="Synthetic Colab model smoke import"><h3>Import complete synthetic Colab model run</h3><p className="market-help">Choose the ZIP exported by the Ridge smoke workflow. The API checks the archive members, SHA-256 links, source revision, model, result, and generated dataset before importing them together. This is synthetic portability evidence only; it makes no market-performance claim. Registering and activating the model remain separate actions.</p><label htmlFor="synthetic-model-smoke-archive">SYNTHETIC COLAB MODEL SMOKE ZIP (up to 20 MiB)</label><input id="synthetic-model-smoke-archive" type="file" accept=".zip,application/zip" onChange={importSyntheticSmokeArchive} disabled={busy} /></section>
    <section className="bt-results bt-form" aria-label="Training manifest registration"><h3>Register Colab dataset manifest</h3><p className="market-help">For provider-backed bundles, register the matching manifest first. The API checks its hash, provider, and affirmative retention, derived-artifact, and cloud-processing attestations before storing the model. Synthetic-only bundles can be imported without a rights review.</p><label htmlFor="training-result-manifest">MATCHING DATASET MANIFEST JSON</label><input id="training-result-manifest" type="file" accept=".json,application/json" onChange={event => { setTrainingResultManifest(event.target.files?.[0] ?? null); setRegisteredTrainingResultManifestSha(""); setRegisteredTrainingResultManifestAvailability(undefined); }} disabled={busy} /><button type="button" className="market-button" onClick={() => void registerTrainingResultManifest()} disabled={busy || !trainingResultManifest}>Register matching manifest</button>{registeredTrainingResultManifestSha && <p className="bt-status" role="status">Manifest registered · unverified · SHA-256 <code>{registeredTrainingResultManifestSha}</code> · {availabilityLabel(registeredTrainingResultManifestAvailability, "legacy manifest without declaration")}</p>}</section>
    <section className="bt-results bt-form" aria-label="Model bundle import"><h3>Import model bundle</h3><p className="market-help">Import the matching bundle after registering its provider-backed dataset manifest. Bundle integrity validation does not verify who produced it or how.</p><label htmlFor="model-bundle">MODEL BUNDLE (.zip or .qmodel)</label><input id="model-bundle" type="file" accept=".zip,.qmodel,application/zip,application/octet-stream" onChange={importBundle} disabled={busy} />
      <p role="status" aria-live="polite" aria-atomic="true">{imported ? "Model bundle imported. Content integrity validated; provenance unverified." : ""}</p>
      {imported && <div className="bt-status"><strong>Model metadata</strong><span>{rightsReviewNote(imported.rights_status)}</span><span>Artifact ID: <code>{imported.artifact_id}</code></span><span>Type / version: {imported.model_type} / {imported.model_version}</span><span>Target: {imported.target}</span><span>Training job: {imported.training_job_id}</span><span>Validation MSE: {validationMetric(imported.validation_mse, imported.rights_status)}</span><details><summary>Feature schema</summary><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{show(imported.feature_columns)}</pre></details><button type="button" className="market-button" disabled={busy || (imported.rights_status !== "affirmative" && imported.rights_status !== "synthetic_only_not_market_evidence") || models.some(model => model.artifact_id === imported.artifact_id)} onClick={() => void act(() => api.registerModel(imported.artifact_id), "Model registered.")}>Register this artifact</button></div>}
    </section>
    <section className="bt-results bt-form" aria-label="Training result import"><h3>Import Colab training result</h3><p className="market-help">After registering the matching manifest and importing its <code>.qmodel</code>, import the training result. Result hashes and settings are checked against that bundle and manifest; this does not prove Colab execution or metric truth. Provider-backed rights attestations remain unverified.</p><label htmlFor="training-result">TRAINING RESULT JSON</label><input id="training-result" type="file" accept=".json,application/json" onChange={importTrainingResult} disabled={busy} />
      {loading ? <p className="state">Loading training results…</p> : trainingResults.length ? trainingResults.map(result => <article className="bt-status" key={result.artifact_id}><strong>Experiment · unverified</strong><span>{result.model_type} · {result.target} · job {result.job_id}</span><span>{rightsReviewNote(result.rights_status)}</span><span>Artifact: <code>{result.artifact_id}</code></span><span>Train {result.train_start}–{result.train_end} · validation {result.validation_start}–{result.validation_end} · train rows {result.train_rows} · validation rows {result.validation_rows}</span><span>Validation MSE: {validationMetric(result.validation_mse, result.rights_status)} · seed {result.seed} · quantlab-core {result.shared_core_version}</span><span>Code revision: <code>{result.source_revision ?? "not recorded"}</code> · source provenance unverified</span><span>Dataset manifest: <code>{result.dataset_manifest_sha256}</code></span><span>{manifestProviderLabel(result.data_provider)}</span><span>{availabilityLabel(result.availability)}</span><span>{featureAvailabilityLabel(result.feature_availability)}</span><span>{eligibilityAvailabilityLabel(result.eligibility_availability)}</span><span>Imported {new Date(result.imported_at).toLocaleString()} · provenance unverified</span></article>) : researchDataEmptyState(hasLoadedData, loadError, "No imported training results.")}
    </section>
    <section className="bt-results bt-form" aria-label="Provider-backed hyperparameter search import"><h3>Import provider-backed Colab hyperparameter search</h3><p className="market-help">Search trials are unverified diagnostics. Select the matching provider-backed training run; the API checks job, manifest, input hashes, rights attestation, exact source SHA, shared-core version, seed, settings, and the selected best trial. Rights attestations remain unverified. A model artifact is linked only when its settings and validation metric match that trial.</p><label htmlFor="search-source-experiment">SOURCE TRAINING RUN</label><select id="search-source-experiment" value={searchExperimentId} onChange={event => setSearchExperimentId(event.target.value)} disabled={busy}><option value="">Choose a provider-backed completed run</option>{experiments.filter(run => run.status === "completed" && run.training_job_sha256 && run.artifact_id && run.data_status !== "synthetic_only_not_market_evidence" && hpoSourceArtifacts.has(run.artifact_id)).map(run => <option key={run.id} value={run.id}>Experiment #{run.id} · {run.model} · {run.train_start}–{run.validation_end}</option>)}</select><label htmlFor="hyperparameter-search-report">HYPERPARAMETER SEARCH JSON (up to 64 KiB)</label><input id="hyperparameter-search-report" type="file" accept=".json,application/json" onChange={event => void importHyperparameterSearch(event, searchExperimentId)} disabled={busy || !searchExperimentId} /></section>
    <section className="bt-results bt-form" aria-label="Synthetic hyperparameter search import"><h3>Import generated synthetic search diagnostics</h3><p className="market-help">Generated-only search trials are unverified diagnostics labeled <code>synthetic_only_not_market_evidence</code>. The API checks the registered strict synthetic manifest, job and input hashes, source SHA, shared-core version, seed, settings, and selected best trial. This report has no provider rights attestation. A matching model artifact may be linked for traceability only.</p><label htmlFor="synthetic-search-source-experiment">SYNTHETIC SOURCE TRAINING RUN</label><select id="synthetic-search-source-experiment" value={syntheticSearchExperimentId} onChange={event => setSyntheticSearchExperimentId(event.target.value)} disabled={busy}><option value="">Choose a generated synthetic completed run</option>{experiments.filter(run => run.status === "completed" && run.training_job_sha256 && run.artifact_id && run.data_status === "synthetic_only_not_market_evidence" && syntheticHpoSourceArtifacts.has(run.artifact_id)).map(run => <option key={run.id} value={run.id}>Experiment #{run.id} · {run.model} · {run.train_start}–{run.validation_end}</option>)}</select><label htmlFor="synthetic-hyperparameter-search-report">SYNTHETIC SEARCH JSON (up to 64 KiB)</label><input id="synthetic-hyperparameter-search-report" type="file" accept=".json,application/json" onChange={event => void importHyperparameterSearch(event, syntheticSearchExperimentId)} disabled={busy || !syntheticSearchExperimentId} /></section>
    <section className="bt-results bt-form" aria-label="Model comparison reports">
      <h3>Import comparison report</h3>
      <p className="market-help"><strong>Unverified imported report.</strong> Diagnostics only: imported metrics are not independently verified and do not establish profitability, statistical significance, or model suitability. Reports cannot register or activate a model.</p>
      <label htmlFor="model-comparison-report">COMPARISON REPORT (.json, up to 128 KiB)</label>
      <input id="model-comparison-report" type="file" accept=".json,application/json" onChange={importComparison} disabled={busy} />
      <h4>Persisted imported reports</h4>
      {loading ? <p className="state">Loading comparison reports…</p> : comparisonReports.length ? comparisonReports.map(record => {
        const report = record.report;
        if (!report) return <article className="bt-status" key={record.artifact_id}>
          <strong>Imported comparison · metrics withheld</strong>
          <span>Artifact ID: <code>{record.artifact_id}</code></span>
          <span>Imported {new Date(record.imported_at).toLocaleString()}</span>
          <span>{rightsReviewNote(record.rights_status)}</span>
        </article>;
        const syntheticReport = isSyntheticModelComparison(report);
        const canShowMetrics = syntheticReport || record.rights_status === "affirmative";
        const baseline = report.report.models.find(summary => summary.model === report.report.baseline_model);
        return <article className="bt-status" key={record.artifact_id}>
          <strong>{syntheticReport ? "Generated synthetic report · diagnostics only · not market evidence" : "Unverified imported report · diagnostics only"}</strong>
          <span>Artifact ID: <code>{record.artifact_id}</code></span>
          <span>Imported {new Date(record.imported_at).toLocaleString()} · target {report.report.target}</span>
          <span>Walk-forward validation folds only · final holdout is not evaluated by this report. Results remain unverified diagnostics.</span>
          <span>{availabilityLabel(report.availability)}</span>
          <span>{featureAvailabilityLabel(report.feature_availability)}</span>
          <span>{eligibilityAvailabilityLabel(report.eligibility_availability)}</span>
          <details><summary>Comparison provenance</summary><span>Job ID: <code>{report.job_id}</code></span><span>Dataset manifest SHA-256: <code>{report.dataset_manifest_sha256}</code></span><span>Input file SHA-256 digests:</span><ul>{Object.entries(report.input_files_sha256).sort(([left], [right]) => left.localeCompare(right)).map(([name, digest]) => <li key={name}><code>{name}</code>: <code>{digest}</code></li>)}</ul><span>Source revision and execution are not independently verified by this report.</span></details>
          {syntheticReport ? <div className="market-help"><strong>Generated synthetic data</strong><span>This report is for diagnostics only and provides no market evidence or provider-rights attestation.</span></div> : <div className="market-help"><strong>Unverified human attestation</strong><span>Provider plan: {report.license_review.provider_plan} · reviewed {report.license_review.reviewed_on} · terms: <code>{report.license_review.terms_url}</code></span><span>{modelComparisonRightsSummary(report.license_review)}</span><span>{modelComparisonRightsNote(report.license_review)}</span><span>This attestation is supplied with the imported report and is not independently verified. Diagnostics only; it does not imply profitability, significance, or model promotion.</span></div>}
          {canShowMetrics ? <>
            {report.report.models.map(summary => <div key={summary.model}>
            <h4>{summary.model === report.report.baseline_model ? "Baseline" : "Candidate"}: {summary.model}</h4>
            <span>Samples: {summary.sample_count} · pooled MSE: {diagnostic(summary.pooled_mse)} · pooled MAE: {diagnostic(summary.pooled_mae)}</span>
            <span>Fold MSE · best: {diagnostic(summary.best_fold_mse)} · median: {diagnostic(summary.median_fold_mse)} · worst: {diagnostic(summary.worst_fold_mse)} · range: {diagnostic(summary.fold_mse_range)}</span>
            {summary.model !== report.report.baseline_model && <span>Paired pooled MSE delta vs {report.report.baseline_model}: {diagnostic(summary.pooled_mse_delta_vs_momentum_baseline)} (negative means lower squared error than baseline)</span>}
            </div>)}
            {baseline && report.report.models.some(summary => summary.model !== baseline.model) && <div className="table-scroll" role="region" aria-label="Paired walk-forward comparison table" tabIndex={0}><table><thead><tr><th scope="col">CANDIDATE</th><th scope="col">FOLD</th><th scope="col">VALIDATION</th><th scope="col">PAIRED SAMPLES</th><th scope="col">BASELINE MSE</th><th scope="col">CANDIDATE MSE</th><th scope="col">MSE DELTA</th></tr></thead><tbody>{report.report.models.filter(summary => summary.model !== baseline.model).flatMap(summary => summary.folds.map((fold, index) => { const baselineFold = baseline.folds[index]; return <tr key={`${summary.model}-${fold.fold}`}><td>{summary.model}</td><td>{fold.fold}</td><td>{fold.validation_start} – {fold.validation_end}</td><td>{fold.sample_count}</td><td>{diagnostic(baselineFold.mse)}</td><td>{diagnostic(fold.mse)}</td><td>{diagnostic(fold.mse_delta_vs_momentum_baseline)}</td></tr>; }))}</tbody></table><p className="market-help">Each candidate fold uses the same dates and observations as the baseline fold. Negative MSE delta means lower squared error for that candidate on this validation fold.</p></div>}
          </> : <p className="market-help">Comparison metrics withheld. {rightsReviewNote(record.rights_status)}</p>}
        </article>;
      }) : researchDataEmptyState(hasLoadedData, loadError, "No imported comparison reports.")}
    </section>
    <section className="bt-results bt-form" aria-label="Export Colab training job"><h3>Prepare Colab training job</h3>
      <p className="market-help">Save <code>training-job.json</code>, <code>dataset-manifest.json</code>, <code>bars.parquet</code> and <code>eligibility.parquet</code> together. Include <code>observation_history.parquet</code> only if the manifest lists it. Downloads stay local until you run the command below.</p>
      <p className="market-help">Date entry checks chronological weekday dates; the shared core applies authoritative XNYS holiday and purge-gap validation when Colab runs the job.</p>
      <label htmlFor="training-dataset-manifest">DATASET MANIFEST (.json)</label><input id="training-dataset-manifest" type="file" accept=".json,application/json" onChange={event => setDatasetManifest(event.target.files?.[0] ?? null)} />
      {datasetManifest && <button type="button" className="market-button" onClick={async () => {
        try {
          const canonical = canonicalManifestJson(parseDatasetManifestBytes(await datasetManifest.arrayBuffer()));
          const url = URL.createObjectURL(new Blob([canonical], { type: "application/json" }));
          const anchor = document.createElement("a"); anchor.href = url; anchor.download = "dataset-manifest.json"; anchor.click(); setTimeout(() => URL.revokeObjectURL(url), 0);
        } catch (err) { setError(err instanceof Error ? err.message : "Could not download selected dataset manifest."); }
      }}>Download selected manifest for Colab</button>}
      {field("Job ID", "jobId")}
      <fieldset><legend>Dataset boundaries (YYYY-MM-DD XNYS sessions)</legend>{field("Development start", "developmentStart", "date")}{field("Development end", "developmentEnd", "date")}{field("Final holdout start", "holdoutStart", "date")}{field("Final holdout end", "holdoutEnd", "date")}</fieldset>
      <fieldset><legend>Development split (six-session purge)</legend>{field("Train start", "trainStart", "date")}{field("Train end", "trainEnd", "date")}{field("Validation start", "validationStart", "date")}{field("Validation end", "validationEnd", "date")}</fieldset>
      {field("Random seed (uint32)", "seed", "number")}
      <label>Model<select value={jobFields.model} onChange={event => setJobFields(current => ({ ...current, model: event.target.value }))}><option value="ridge">Ridge regression</option><option value="lightgbm">LightGBM</option></select></label>
      {jobFields.model === "ridge" ? field("Ridge alpha", "alpha", "number") : <>{field("Learning rate", "learningRate", "number")}{field("Number of leaves", "numLeaves", "number")}{field("Boosting rounds", "rounds", "number")}</>}
      <button type="button" className="market-button" disabled={busy || !datasetManifest} onClick={() => void exportTrainingJob()}>Download training job JSON</button>
      <details>
        <summary>Train with the Colab CLI</summary>
        <p>Confirm that your data rights allow cloud processing and that the free session is ready. From the matching QuantLab source checkout, replace the example folder with your job folder.</p>
        <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}><code>{'.venv/bin/python scripts/run_colab_checks.py --session quantlab-verify --sha "$(git rev-parse HEAD)" --free --training-inputs /path/to/job train'}</code></pre>
        <a href="https://github.com/brendonwang/QuantLab/blob/codex/quantlab-corrected-allocation/colab/README.md#run-from-the-command-line" target="_blank" rel="noopener noreferrer">Colab CLI setup and verification</a>
      </details>
    </section>
    <section className="bt-results" aria-label="Registered models"><h3>Registry</h3>{loading ? <p className="state">Loading models…</p> : models.length ? models.map(model => {
      const modelUseAllowed = localModelUseAllowed(model.rights_status);
      const modelImportance = modelUseAllowed ? importance[model.artifact_id] : undefined;
      const hasImportance = modelImportance !== undefined && modelImportance !== "loading" && modelImportance !== "error";
      return <article className="bt-status" key={model.artifact_id}><strong>{model.model_type} · registry v{model.registry_version} · Unverified</strong><span>{manifestProviderLabel(trainingResultProviders.get(model.artifact_id))}</span><span>{rightsReviewNote(model.rights_status)}</span><span>Artifact ID: <code>{model.artifact_id}</code></span><span>Target: {model.target}</span><span>Bundle version: {model.bundle_version}</span><span>Validation MSE for this target: {model.validation_mse === null || !localModelUseAllowed(model.rights_status) ? `Withheld · ${model.rights_status ?? "rights status unavailable"}` : `${diagnostic(model.validation_mse)} · unverified diagnostic; not evidence of profitability or live performance`}</span><details><summary>Feature schema</summary><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{show(model.feature_columns)}</pre></details><details onToggle={event => { if (event.currentTarget.open && !modelImportance && modelUseAllowed) void loadImportance(model.artifact_id); }}><summary>Feature importance · global · unverified</summary>{!modelUseAllowed && <p className="market-help">Feature importance withheld. {rightsReviewNote(model.rights_status)}</p>}{modelImportance === "loading" && <p className="state">Loading importance…</p>}{modelImportance === "error" && <p role="alert">Could not load feature importance. <button type="button" onClick={() => void loadImportance(model.artifact_id)}>Retry</button></p>}{hasImportance && <><p className="market-help">{modelImportance.method === "ridge_standardized_coefficient" ? "Ridge is a global conditional coefficient per training-standardized feature; correlated inputs can redistribute weight. It is not causal or per-row. " : "LightGBM gain is aggregate training split-loss reduction; it is unsigned, not causal or per-row. "}Shares normalize within this model only. Provenance remains unverified.</p><div className="table-scroll" role="region" aria-label={`Feature importance for ${model.model_type} artifact ${model.artifact_id}`} tabIndex={0}><table><thead><tr><th scope="col">FEATURE</th><th scope="col">{modelImportance.method === "ridge_standardized_coefficient" ? "SIGNED COEFFICIENT" : "GAIN"}</th><th scope="col">IMPORTANCE</th><th scope="col">WITHIN-MODEL SHARE</th></tr></thead><tbody>{modelImportance.features.map(row => <tr key={row.feature}><td>{row.feature}</td><td>{row.value.toExponential(3)}</td><td>{row.importance.toExponential(3)}</td><td>{(row.share * 100).toFixed(2)}%</td></tr>)}</tbody></table></div></>}</details><button type="button" className="market-button" aria-label={`Activate explicitly (${model.model_type} model, artifact ${model.artifact_id})`} disabled={busy || !modelUseAllowed || active.some(item => item.target === model.target && item.artifact_id === model.artifact_id)} onClick={() => void act(() => api.activateModel(model.artifact_id), "Model activated.")}>Activate explicitly</button></article>;
    }) : researchDataEmptyState(hasLoadedData, loadError, "No registered models.")}</section>
    <section className="bt-results" aria-label="Active models"><h3>Active models</h3>{loading ? <p className="state">Loading active models…</p> : active.length ? active.map(model => <div className="bt-status" key={model.target}><strong>{model.target} · active · Unverified</strong><span>{manifestProviderLabel(trainingResultProviders.get(model.artifact_id))}</span><span>{rightsReviewNote(model.rights_status)}</span><span>Artifact ID: <code>{model.artifact_id}</code></span><span>{model.model_type} · bundle {model.bundle_version} · registry v{model.registry_version}</span></div>) : researchDataEmptyState(hasLoadedData, loadError, "No active models.")}</section>
    <section className="bt-results bt-form" aria-label="Local model inference"><h3>Forecast with a registered model</h3>
      <p className="market-help">Forecast only. This uses local point-in-time data and creates no orders. Data freshness, eligibility, and model provenance remain unverified.</p>
      <label htmlFor="inference-model">REGISTERED MODEL</label><select id="inference-model" value={inferenceArtifactId} onChange={event => { clearInference(); setInferenceArtifactId(event.target.value); }} disabled={inferenceBusy || universeBusy}><option value="">Choose a model</option>{models.map(model => <option key={model.artifact_id} value={model.artifact_id} disabled={model.rights_status !== "affirmative" && model.rights_status !== "synthetic_only_not_market_evidence"}>{model.model_type} · v{model.registry_version} · {model.artifact_id.slice(0, 12)}{model.rights_status === "incomplete" ? " · rights review incomplete" : model.rights_status === "nonaffirmative" ? " · local use not affirmed" : ""}</option>)}</select>
      <label htmlFor="inference-date">SIGNAL SESSION (XNYS)</label><input id="inference-date" type="date" value={inferenceDate} onChange={event => { clearInference(); setDefaultETFEligibility(null); setUniverseNotice(""); setInferenceDate(event.target.value); }} disabled={inferenceBusy || universeBusy} />
      <label htmlFor="inference-availability">INPUT AVAILABILITY POLICY</label><select id="inference-availability" value={inferenceAvailabilityPolicy} onChange={event => { clearInference(); setInferenceAvailabilityPolicy(event.target.value as "observed_receipt" | "reconstructed_assumption"); }} disabled={inferenceBusy || universeBusy}><option value="reconstructed_assumption">Reconstructed assumption</option><option value="observed_receipt">Observed receipt history</option></select>
      <label htmlFor="inference-cutoff">SIGNAL CUTOFF (NEW YORK TIME)</label><input id="inference-cutoff" type="time" value={inferenceCutoffTime} min="16:00" required onChange={event => { clearInference(); setInferenceCutoffTime(event.target.value); }} disabled={inferenceBusy || universeBusy} />
      <p className="market-help">Observed mode uses only explicitly recorded provider receipts through the cutoff and blocks on missing history. Reconstructed mode uses the current stored snapshot and labels after-close availability as an assumption; neither policy verifies provider publication time or current data freshness.</p>
      <button type="button" className="market-button secondary" onClick={() => void loadDefaultETFEligibility()} disabled={inferenceBusy || universeBusy || !inferenceDate}>{universeBusy ? "Loading universe…" : "Load default ETF universe"}</button>
      <p className="market-help">Loads point-in-time members from issuer inception dates. The fixed curated set does not claim survivorship-free ETF history; missing local bars block inference.</p>
      {universeNotice && <p className="market-help" role="status" aria-live="polite">{universeNotice}</p>}
      <label htmlFor="inference-symbols">ELIGIBLE SYMBOLS (comma or space separated)</label><textarea id="inference-symbols" value={inferenceSymbols} onChange={event => { clearInference(); setDefaultETFEligibility(null); setUniverseNotice(""); setInferenceSymbols(event.target.value); }} disabled={inferenceBusy || universeBusy} rows={3} />
      <label htmlFor="eligibility-source">ELIGIBILITY SOURCE</label><input id="eligibility-source" value={eligibilitySource} onChange={event => { clearInference(); setDefaultETFEligibility(null); setUniverseNotice(""); setEligibilitySource(event.target.value); }} disabled={inferenceBusy || universeBusy} maxLength={64} />
      <button type="button" className="market-button" onClick={() => void runInference()} disabled={inferenceBusy || universeBusy || !models.some(model => model.artifact_id === inferenceArtifactId && (model.rights_status === "affirmative" || model.rights_status === "synthetic_only_not_market_evidence"))}>{inferenceBusy ? "Forecasting…" : "Run local forecast"}</button>
      {inferenceError && <p className="bt-error" role="alert">{inferenceError}</p>}
      <p role="status" aria-live="polite" aria-atomic="true">{inferenceBusy ? "Forecasting with the selected model…" : inference ? `Forecast ready · ${inference.predictions.length} predictions · provenance, eligibility, and freshness unverified · no orders created.` : ""}</p>
      {inference && <div className="bt-status"><strong>Forecast only · provenance, eligibility, and freshness unverified</strong><span>Signal session {inference.signal_session} · {inference.model_type} {inference.model_version} · target {inference.target}</span><span>Input availability: {inference.data_availability.status} · {inference.data_availability.basis}{"signal_cutoff" in inference.data_availability ? ` · cutoff ${inference.data_availability.signal_cutoff}` : ""}</span>{"assumption" in inference.data_availability && <span>Assumption: {inference.data_availability.assumption}</span>}{"receipt_lineage_sha256" in inference.data_availability && <span>Receipt lineage SHA-256: <code>{inference.data_availability.receipt_lineage_sha256}</code></span>}{inference.universe_snapshot && <span>Universe snapshot: {inference.universe_snapshot.universe_id} v{inference.universe_snapshot.version} · {inference.universe_snapshot.note}</span>}<span>Artifact ID: <code>{inference.artifact_id}</code></span><span>Eligibility source: {inference.eligibility_source} · no orders created</span><div className="table-scroll" role="region" aria-label="Local forecast prediction table" tabIndex={0}><table><thead><tr><th scope="col">SYMBOL</th><th scope="col">EXPECTED ABSOLUTE RETURN · 5 SESSIONS</th></tr></thead><tbody>{inference.predictions.map(row => <tr key={row.symbol}><td>{row.symbol}</td><td>{(row.expected_absolute_return_5d * 100).toFixed(3)}%</td></tr>)}</tbody></table></div></div>}
    </section>
    <section className="bt-results" aria-label="Experiment history"><h3>Experiment history</h3>{loading ? <p className="state">Loading experiments…</p> : providerExperiments.length ? providerExperiments.map(experimentCard) : researchDataEmptyState(hasLoadedData, loadError, "No provider-backed experiments.")}</section>
    <section className="bt-results" aria-label="Generated synthetic diagnostics"><h3>Generated synthetic diagnostics</h3><p className="market-help">These runs are labeled <code>synthetic_only_not_market_evidence</code> and are kept separate from provider-backed experiment history.</p>{loading ? <p className="state">Loading experiments…</p> : syntheticExperiments.length ? syntheticExperiments.map(experimentCard) : researchDataEmptyState(hasLoadedData, loadError, "No generated synthetic diagnostics.")}</section>
    </section>
  </>;
}
