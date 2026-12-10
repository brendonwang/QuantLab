export type Strategy = { id: number; version: number; name: string; description: string | null; config: Record<string, unknown>; archived: boolean };
export type CorporateActionEvent = { event_id: string; action_type: "cash_dividends" | "forward_splits" | "reverse_splits" | "capital_gains_distributions"; process_date: string; effective_date: string; record_sha256: string };
export type DailyBar = {
  symbol: string; session: string; open: number; high: number; low: number; close: number;
  volume: number; provider: string; license: string;
  data_origin: "provider_api" | "operator_csv" | "synthetic_generated" | "unspecified";
  adjusted_open: number | null;
  adjusted_high: number | null; adjusted_low: number | null; adjusted_close: number | null;
  adjusted_volume: number | null; dividend_cash: number; split_factor: number;
  corporate_actions_status: "unknown" | "snapshot" | "verified";
  corporate_action_events: CorporateActionEvent[];
  operator_rights_attestation: RightsReview | null;
};
export type BackgroundJobStatus = "queued" | "running" | "completed" | "failed";
export type BacktestJob = { id: number; status: BackgroundJobStatus; phase: "queued" | "preparing" | "simulating" | "finalizing" | "completed" | "failed"; completed_sessions: number | null; total_sessions: number | null; created_at: string; started_at: string | null; finished_at: string | null; error: string | null; artifact_id: string | null; strategy_id: number | null; strategy_version: number | null };
export type BacktestManifest = {
  code_revision: string;
  shared_core_version: string;
  input_bars_sha256: string;
  provider_labels: string[];
  license_labels: string[];
  data_origins?: ("provider_api" | "operator_csv" | "synthetic_generated" | "unspecified")[];
  corporate_actions_statuses?: ("unknown" | "snapshot" | "verified")[];
  operator_rights_attestations?: { status: "unverified"; review: RightsReview }[];
  parameters: { allocation_method?: string; [key: string]: unknown };
  events: { signal_session: string; execution_session: string; weights: Record<string, number>; cash_weight: number; actual_weights?: Record<string, number>; actual_cash_weight?: number; optimizer_diagnostics?: { expected_return_5d: number; expected_risk_5d: number; turnover_fraction: number | null; estimated_cost_fraction: number | null; actual_sector_exposure: Record<string, number> | null; target_sector_exposure: Record<string, number> | null; sector_classifications?: Record<string, Record<string, number>> | null }; signals: { symbol: string; expected_absolute_return_5d: number; expected_benchmark_return_5d: number; expected_excess_return_5d: number }[] }[];
};
export type BacktestArtifact = { run_id: string; manifest: BacktestManifest; result: { daily: { session: string; equity: number; cash: number; positions: Record<string, number> }[]; final_ledger: { cash: number; positions: Record<string, number>; fills: { fill: { order_id: string; symbol: string; session: string; side: string; requested_quantity: number; filled_quantity: number; unfilled_quantity: number; fill_price: number | null }; fee: number; cash_change: number }[]; corporate_actions: { symbol: string; session: string; split_factor: number; dividend_cash: number; shares_before: number; shares_after: number; cash_change: number }[] } }; performance: { strategy: Record<string, number | null>; benchmark: Record<string, number | null>; benchmark_equity: { session: string; equity: number }[]; benchmark_relative_return: number | null; tracking_error: number | null; information_ratio: number | null } };
export type PaperTradingAccount = { id: string; mode: "local_simulated"; currency: "USD"; cash_usd: number; equity_usd: number; positions: { symbol: string; quantity: number; market_value_usd: number }[] };
export type PaperAccountReference = Pick<PaperTradingAccount, "id">;
export type PaperTradingOrder = { mode: "local_simulated"; client_order_id: string; broker_order_id: string | null; symbol: string; side: "buy" | "sell"; quantity: number; signal_session: string; eligible_session: string; status: "accepted" | "partially_filled" | "filled" | "canceled" | "rejected"; rejection_reason: string | null; filled_quantity: number; average_fill_price_usd: number | null };
export type PaperTradingAccountDetail = { account: PaperTradingAccount; orders: PaperTradingOrder[]; emergency_stop: boolean; data_session: string | null; data_status: "available" | "missing"; equity_curve: { session: string; equity_usd: number; cash_usd: number }[]; execution_assumptions: { commission_bps: 0; slippage_bps: 0; participation_rate: number } };
export type SupervisedPaperTargetSnapshot = {
  account_id: string; session_id: string; signal_session: string; strategy_id: number; strategy_version: number; strategy_name: string;
  status: "queued" | "calculated" | "blocked" | "generated" | "failed"; weights: Record<string, number> | null; cash_weight: number | null;
  rights_status: RightsDisplayStatus | "not_applicable"; is_stale: boolean;
  optimizer_diagnostics: {
    expected_return_5d: number; expected_risk_5d: number; turnover_fraction: number | null; estimated_cost_fraction: number | null;
    actual_sector_exposure: Record<string, number> | null; target_sector_exposure: Record<string, number> | null;
    sector_classifications: Record<string, Record<string, number>> | null;
  } | null;
  optimizer_inputs: {
    method: "mean_variance"; scope: "effective_optimizer_settings_only"; signal_session: string; horizon_sessions: 5; risk_aversion: number; max_weight: number;
    constraints: {
      current_weights: Record<string, number>; turnover_penalty: number;
      transaction_cost_model: { commission_bps: number; slippage_bps: number; cost_basis: "modeled_not_observed" };
      min_cash_weight: number; symbol_max_weights: Record<string, number> | null;
      average_daily_dollar_volume: Record<string, number> | null; portfolio_equity: number | null; participation_rate: number;
      sector_exposures: Record<string, Record<string, number>> | null; max_sector_exposure: number | null;
    };
  } | null;
};
export type SupervisedPaperSession = {
  id: string; account_id: string; strategy_id: number; strategy_version: number; strategy_name: string;
  mode: "local_simulated"; data_source: "replayed_bars"; status: "active" | "stopped" | "interrupted" | "failed";
  process_id: number | null; heartbeat_at: string | null; connection_state: "connected" | "disconnected";
  risk_limits: { local_paper_max_symbol_weight: number }; last_reconciliation_at: string | null;
  pending_signal_session: string | null; last_signal_session: string | null;
  last_signal_status: "idle" | "queued" | "generated" | "blocked" | "failed";
  last_signal_order_ids: string[]; last_signal_at: string | null;
  last_risk_outcome: "not_run" | "passed" | "blocked" | "not_applicable"; last_error: string | null;
  started_at: string; stopped_at: string | null;
};
export type PaperOrderActionResult = { canceled_order_ids: string[]; failures: { order_id: string; code: string }[] };
export type PaperOrderReconciliation = PaperOrderActionResult & { updated_order_ids: string[]; discrepancies: string[] };
export type AlpacaPaperOrder = Omit<PaperTradingOrder, "mode"> & { mode: "alpaca_paper" };
export type AlpacaPaperSnapshot = { account: { mode: "alpaca_paper"; account_id: string; currency: "USD"; cash_usd: number; equity_usd: number }; positions: { mode: "alpaca_paper"; symbol: string; quantity: number; market_value_usd: number }[]; orders: AlpacaPaperOrder[] };
export type AlpacaPaperIntent = { broker_account_id: string; client_order_id: string; status: "intent" | "unknown" | "submitted" | "rejected"; request: Pick<PaperTradingOrder, "client_order_id" | "symbol" | "side" | "quantity" | "signal_session">; snapshot: AlpacaPaperOrder | null };
export type AlpacaPaperSnapshotResponse = { status: "connected"; snapshot: AlpacaPaperSnapshot; intents: AlpacaPaperIntent[]; emergency_stopped_account_ids: string[] } | { status: "not_configured" | "misconfigured" | "unavailable"; snapshot: null; intents: AlpacaPaperIntent[]; emergency_stopped_account_ids: string[] };
/** Legacy v1 records omit the three newer scopes; those permissions are unknown. */
export type RightsReviewV1 = {
  rights_review_version?: undefined;
  local_retention_allowed: boolean;
  derived_artifacts_allowed: boolean;
  cloud_processing_allowed: boolean;
  personal_research_allowed?: undefined;
  local_visualization_allowed?: undefined;
  redistribution_allowed?: undefined;
};
export type RightsReviewV2 = {
  rights_review_version: 2;
  local_retention_allowed: boolean;
  derived_artifacts_allowed: boolean;
  cloud_processing_allowed: boolean;
  personal_research_allowed: boolean;
  local_visualization_allowed: boolean;
  redistribution_allowed: boolean;
};
export type RightsReview = { provider: string; plan_tier: string; feed?: string; terms_url: string; reviewed_on: string } & (RightsReviewV1 | RightsReviewV2);
export type RightsDisplayStatus = "affirmative" | "incomplete" | "nonaffirmative" | "synthetic_only_not_market_evidence";
export type Diagnostics = { status: "ok" | "degraded"; workers: { backtest: "alive" | "unavailable"; supervised_paper_sessions: "alive" | "unavailable" }; app_version: string; code_revision: string; market_data_provider: { provider: string; token_configured: boolean; token_environment_override: boolean; rights_review_configured: boolean; rights_review: RightsReview | null }; alpaca_market_data: { api_key_configured: boolean; secret_key_configured: boolean; rights_review_configured: boolean; rights_review: RightsReview | null }; broker_credentials: { alpaca_api_key_configured: boolean; alpaca_secret_key_configured: boolean; environment_override: boolean }; risk_limits: { local_paper_max_symbol_weight: number | null }; data_dir: string; storage: { total_bytes: number; free_bytes: number }; storage_paths: Record<string, { path: string; exists: boolean }>; log: { name: string; size_bytes: number; lines: string[] } };
export type StorageUsage = { areas: Record<string, number>; total_bytes: number };
export type MarketDataQuality = {
  symbol: string; start: string; end: string; expected_sessions: number; observed_sessions: number;
  valid: boolean; missing_sessions: string[]; duplicate_sessions: string[];
  unexpected_sessions: string[]; corporate_actions_status_counts: Record<"unknown" | "snapshot" | "verified", number>;
  snapshot_sha256: string | null;
};
export type StoredInstrument = { symbol: string; first_session: string; last_session: string; bar_count: number };
export type SyntheticDemo = { strategy: Strategy; symbol: string; start: string; end: string; row_count: number; provider: "synthetic"; license: "generated" };
export type MarketDataIngestion = {
  id: number; status: BackgroundJobStatus; symbol: string; rights_review: RightsReview | null;
  start: string; end: string; refresh_existing: boolean;
  created_at: string; started_at: string | null;
  finished_at: string | null; error: string | null; row_count: number | null;
};
export type MarketDataIngestionRequest = Pick<MarketDataIngestion, "id" | "symbol" | "start" | "end" | "refresh_existing"> & { status: "queued" };
export type HistoricalDataProvider = "tiingo" | "alpaca";
export type CsvMarketDataImport = { symbol: string; start: string; end: string; row_count: number; provider: string; license: string };
export type AlpacaMarketDataFeed = "iex" | "otc" | "sip" | "boats";
export type Experiment = { verification_status: "unverified"; data_status: "synthetic_only_not_market_evidence" | null; rights_status: RightsDisplayStatus; id: number; status: "completed" | "failed"; model: "momentum_baseline" | "ridge" | "lightgbm"; target: "absolute_five_session_open_to_open_return"; train_start: string; train_end: string; validation_start: string; validation_end: string; seed: number; model_settings: Record<string, unknown>; feature_availability?: FeatureAvailability | null; eligibility_availability?: EligibilityAvailability | null; trials: { settings: Record<string, unknown>; validation_mse: number }[]; selected_validation_mse: number | null; code_revision: string; shared_core_version: string; artifact_id: string | null; training_job_sha256: string | null; failure_code: "data_unavailable" | "insufficient_samples" | "training_error" | "validation_error" | null; created_at: string };
export type ProviderTrainingAvailability =
  | { status: "unknown"; basis: "provider_publication_unverified" }
  | { status: "reconstructed_assumption"; basis: "caller_supplied_assumption"; assumption: string };
export type SyntheticTrainingAvailability = { status: "unavailable"; basis: "synthetic_data_has_no_provider_availability" };
export type TrainingManifestAvailability = ProviderTrainingAvailability | SyntheticTrainingAvailability;
export type TrainingResultAvailability = TrainingManifestAvailability | { status: "unknown"; basis: "legacy_manifest_without_declaration" };
export type FeatureAvailability = { mode: "observed_receipt"; history_sha256: string; signal_cutoff_minutes_after_close: number } | { mode: "reconstructed_snapshot" | "synthetic"; signal_cutoff_minutes_after_close: number };
export type EligibilityAvailability = { mode: "reconstructed_snapshot"; basis: "current_manifest_snapshot_unverified" } | { mode: "synthetic"; basis: "synthetic_generated_eligibility" };
export type RegisteredTrainingDatasetManifest = { verification_status: "unverified"; sha256: string; created_at: string };
export type ImportedTrainingResult = { verification_status: "unverified"; rights_status: RightsDisplayStatus; artifact_id: string; job_id: string; target: string; model_type: string; model_settings: Record<string, unknown>; seed: number; train_start: string; train_end: string; validation_start: string; validation_end: string; train_rows: number; validation_rows: number; validation_mse: number | null; shared_core_version: string; source_revision?: string | null; dataset_manifest_sha256: string; input_files_sha256: Record<string, string>; result_sha256: string; data_provider: "tiingo" | "alpaca" | "synthetic" | null; availability?: TrainingResultAvailability; feature_availability?: FeatureAvailability; eligibility_availability?: EligibilityAvailability; imported_at: string };
export type ImportedModel = { artifact_id: string; model_type: string; model_version: string; target: string; feature_columns: string[]; validation_mse: number | null; rights_status: RightsDisplayStatus; training_job_id: string; integrity_validated: true; provenance_verified: false };
export type RegisteredModel = { artifact_id: string; target: string; model_type: string; bundle_version: string; feature_columns: string[]; validation_mse: number | null; registry_version: number; provenance_verified: false; rights_status: RightsDisplayStatus; created_at: string };
export type ModelImportance = { artifact_id: string; target: string; model_type: string; provenance_verified: false; method: "ridge_standardized_coefficient" | "lightgbm_gain"; features: { feature: string; value: number; importance: number; share: number }[] };
export type ActiveModel = { target: string; artifact_id: string; registry_version: number; model_type: string; bundle_version: string; provenance_verified: false; rights_status: RightsDisplayStatus; activated_at: string };
export type SignalDataAvailability =
  | { policy: "observed_receipt"; status: "observed_receipt"; basis: string; signal_cutoff: string; receipt_lineage_sha256: string }
  | { policy: "reconstructed_assumption"; status: "reconstructed_assumption"; basis: string; signal_cutoff: string; assumption: string }
  | { policy: "reconstructed_assumption"; status: "synthetic_only_not_market_evidence"; basis: string };
type InferenceAvailabilityFields = { availability_policy?: "observed_receipt" | "reconstructed_assumption"; signal_cutoff_time?: string };
export type ModelInferenceRequest =
  | ({ as_of: string; eligible_symbols: string[]; eligibility_source: string; universe_id?: never; universe_version?: never } & InferenceAvailabilityFields)
  | ({ as_of: string; universe_id: string; universe_version: number; eligible_symbols?: never; eligibility_source?: never } & InferenceAvailabilityFields);
export type ModelInference = { artifact_id: string; model_type: string; model_version: string; target: string; signal_session: string; market_symbol: string; eligibility_source: string; eligibility_source_verified: false; data_freshness_verified: false; data_availability: SignalDataAvailability; provenance_verified: false; forecast_only: true; orders_created: false; predictions: { symbol: string; expected_absolute_return_5d: number }[]; universe_snapshot?: DefaultETFUniverse };
export type DefaultETFUniverse = { universe_id: string; version: number; name: string; eligibility_source: string; eligibility_rule: string; default_max_weight: number; instruments: { symbol: string; name: string; inception_date: string; source_url: string }[]; note: string };
export type DefaultETFEligibility = { universe_id: string; version: number; as_of: string; eligibility_source: string; symbols: string[] };
export type ModelComparisonFold = { fold: number; validation_start: string; validation_end: string; sample_count: number; mse: number; mae: number; mse_delta_vs_momentum_baseline: number };
export type ModelComparisonSummary = { model: string; sample_count: number; pooled_mse: number; pooled_mae: number; best_fold_mse: number; median_fold_mse: number; worst_fold_mse: number; fold_mse_range: number; pooled_mse_delta_vs_momentum_baseline: number; folds: ModelComparisonFold[] };
/** Legacy v1 reviews have no recorded value for personal research, local visualization, or redistribution. */
export type ModelComparisonLicenseReviewV1 = {
  rights_review_version?: undefined;
  provider_plan: string;
  reviewed_on: string;
  terms_url: string;
  source_retention_allowed: boolean;
  derived_artifacts_allowed: boolean;
  cloud_processing_allowed: boolean;
  personal_research_allowed?: undefined;
  local_visualization_allowed?: undefined;
  redistribution_allowed?: undefined;
};
export type ModelComparisonLicenseReviewV2 = {
  rights_review_version: 2;
  provider_plan: string;
  reviewed_on: string;
  terms_url: string;
  source_retention_allowed: boolean;
  derived_artifacts_allowed: boolean;
  cloud_processing_allowed: boolean;
  personal_research_allowed: boolean;
  local_visualization_allowed: boolean;
  redistribution_allowed: boolean;
};
export type ModelComparisonLicenseReview = ModelComparisonLicenseReviewV1 | ModelComparisonLicenseReviewV2;
export type ModelComparisonMetrics = { target: string; verification_status: "unverified"; baseline_model: string; models: ModelComparisonSummary[] };
export type ModelComparisonEnvelope = { format: "quantlab-model-comparison-v2" | "quantlab-model-comparison-v3"; job_id: string; dataset_manifest_sha256: string; input_files_sha256: Record<string, string>; availability?: TrainingManifestAvailability; feature_availability?: FeatureAvailability; eligibility_availability?: EligibilityAvailability; license_review: ModelComparisonLicenseReview; report: ModelComparisonMetrics };
export type SyntheticModelComparisonEnvelope = { format: "quantlab-model-comparison-synthetic-v1" | "quantlab-model-comparison-synthetic-v2"; data_status: "synthetic_only_not_market_evidence"; job_id: string; dataset_manifest_sha256: string; input_files_sha256: Record<string, string>; availability?: SyntheticTrainingAvailability; feature_availability?: FeatureAvailability; eligibility_availability?: EligibilityAvailability; report: ModelComparisonMetrics };
export type ImportedModelComparison = { artifact_id: string; imported_at: string; rights_status?: RightsDisplayStatus; report: ModelComparisonEnvelope | SyntheticModelComparisonEnvelope | null };
export type TrainingDatasetManifest =
  | { format: "quantlab-training-dataset-v2"; provider: "tiingo"; eligibility_source: string; availability?: ProviderTrainingAvailability; files: Record<"bars.parquet" | "eligibility.parquet", string>; license_review: ModelComparisonLicenseReview }
  | { format: "quantlab-training-dataset-v3"; provider: "Alpaca"; eligibility_source: string; availability?: ProviderTrainingAvailability; files: Record<"bars.parquet" | "eligibility.parquet", string>; market_data: { feed: "iex" | "otc" | "sip" | "boats"; adjustment: "all" }; license_review: ModelComparisonLicenseReview }
  | { format: "quantlab-synthetic-training-dataset-v1"; provider: "synthetic"; eligibility_source: "all non-benchmark generated symbols per session"; availability?: SyntheticTrainingAvailability; generator: { name: "quantlab_core.synthetic_daily_bars"; seed: number; symbols: string[]; sessions: string[]; eligibility_policy: "all_non_benchmark_symbols_each_session" }; files: Record<"bars.parquet" | "eligibility.parquet", string> };

const API_BASE = (process.env.NEXT_PUBLIC_API_URL ?? "").replace(/\/$/, "");

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(detail || `Request failed (${response.status})`);
  }
  return response.json();
}

export const api = {
  health: () => request<{ status: "ok" }>("/api/health"),
  diagnostics: () => request<Diagnostics>("/api/settings/diagnostics", { cache: "no-store" }),
  clearServiceLog: () => request<{ cleared: boolean }>("/api/settings/logs/clear", { method: "POST" }),
  saveProviderCredentials: (credentials: { provider: "tiingo"; token: string } | { provider: "alpaca"; api_key: string; secret_key: string }) =>
    request<{ saved: boolean; provider: string }>("/api/settings/provider-credentials", { method: "PUT", body: JSON.stringify(credentials) }),
  clearProviderCredentials: (provider: "tiingo" | "alpaca") =>
    request<{ cleared: boolean; provider: string }>("/api/settings/provider-credentials", { method: "DELETE", body: JSON.stringify({ provider }) }),
  updateRiskLimits: (local_paper_max_symbol_weight: number) =>
    request<{ local_paper_max_symbol_weight: number }>("/api/settings/risk-limits", {
      method: "PUT",
      body: JSON.stringify({ local_paper_max_symbol_weight }),
    }),
  storageUsage: () => request<StorageUsage>("/api/settings/storage-usage"),
  listStrategies: () => request<Strategy[]>("/api/strategies"),
  getDefaultETFUniverse: () => request<DefaultETFUniverse>("/api/universes/default"),
  getDefaultETFEligibility: (asOf: string) => request<DefaultETFEligibility>(`/api/universes/default/eligibility?${new URLSearchParams({ as_of: asOf })}`),
  createStrategy: (strategy: { name: string; description?: string | null; config?: Record<string, unknown> }) =>
    request<Strategy>("/api/strategies", {
      method: "POST",
      body: JSON.stringify(strategy),
    }),
  updateStrategy: (id: number, strategy: { name?: string; description?: string | null; config?: Record<string, unknown> }) =>
    request<Strategy>(`/api/strategies/${id}`, { method: "PATCH", body: JSON.stringify(strategy) }),
  archiveStrategy: (id: number) =>
    request<Strategy>(`/api/strategies/${id}/archive`, { method: "POST" }),
  duplicateStrategy: (strategy: { name: string; description?: string; config: Record<string, unknown> }) =>
    request<Strategy>("/api/strategies", { method: "POST", body: JSON.stringify(strategy) }),
  getMarketData: (symbol: string, start: string, end: string) =>
    request<DailyBar[]>(`/api/market-data/${encodeURIComponent(symbol)}?start=${start}&end=${end}`),
  searchStoredInstruments: (query: string) =>
    request<StoredInstrument[]>(`/api/market-data/search?q=${encodeURIComponent(query)}`),
  createSyntheticDemo: (symbol: string, start: string, end: string) =>
    request<SyntheticDemo>(`/api/market-data/demo?symbol=${encodeURIComponent(symbol)}&start=${start}&end=${end}`, { method: "POST" }),
  getMarketDataQuality: (symbol: string, start: string, end: string) =>
    request<MarketDataQuality>(`/api/market-data/${encodeURIComponent(symbol)}/quality?start=${start}&end=${end}`),
  importMarketDataCsv: (symbol: string, start: string, end: string, provider: HistoricalDataProvider, license: string, file: File, feed?: AlpacaMarketDataFeed) => {
    const query = new URLSearchParams({
      start,
      end,
      provider: provider === "tiingo" ? "Tiingo" : "Alpaca",
      license,
      ...(provider === "alpaca" && feed ? { feed } : {}),
    });
    return request<CsvMarketDataImport>(`/api/market-data/${encodeURIComponent(symbol)}/import-csv?${query}`, {
      method: "POST",
      headers: { "Content-Type": "text/csv" },
      body: file,
    });
  },
  listExperiments: () => request<Experiment[]>("/api/experiments"),
  importHyperparameterSearch: (experimentId: number, report: ArrayBuffer) => request<Experiment>(`/api/experiments/${experimentId}/hyperparameter-search/import`, { method: "POST", headers: { "Content-Type": "application/json" }, body: report }),
  validateTrainingJob: (job: string) => request<{ valid: true }>("/api/training-jobs/validate", { method: "POST", body: job }),
  registerTrainingDatasetManifest: (manifest: TrainingDatasetManifest) => request<RegisteredTrainingDatasetManifest>("/api/training-dataset-manifests", { method: "POST", body: JSON.stringify(manifest) }),
  importTrainingResult: (result: ArrayBuffer) => request<ImportedTrainingResult>("/api/training-results/import", { method: "POST", body: result }),
  importSyntheticModelSmokeArchive: (archive: ArrayBuffer) => request<{ model: ImportedModel; training_result: ImportedTrainingResult }>("/api/models/import-synthetic-smoke", { method: "POST", headers: { "Content-Type": "application/zip" }, body: archive }),
  listTrainingResults: () => request<ImportedTrainingResult[]>("/api/training-results"),
  importModel: (bundle: ArrayBuffer) => request<ImportedModel>("/api/models/import", { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: bundle }),
  registerModel: (artifactId: string) => request<RegisteredModel>(`/api/models/${encodeURIComponent(artifactId)}/register`, { method: "POST" }),
  listModels: () => request<RegisteredModel[]>("/api/models"),
  modelImportance: (artifactId: string) => request<ModelImportance>(`/api/models/${encodeURIComponent(artifactId)}/importance`),
  activateModel: (artifactId: string) => request<ActiveModel>(`/api/models/${encodeURIComponent(artifactId)}/activate`, { method: "POST" }),
  predictWithModel: (artifactId: string, payload: ModelInferenceRequest) => request<ModelInference>(`/api/models/${encodeURIComponent(artifactId)}/predict`, { method: "POST", body: JSON.stringify(payload) }),
  listModelComparisons: () => request<{ reports: ImportedModelComparison[] }>("/api/model-comparisons"),
  importModelComparison: (bytes: ArrayBuffer) => request<ImportedModelComparison>("/api/model-comparisons/import", { method: "POST", headers: { "Content-Type": "application/json" }, body: bytes }),
  listActiveModels: () => request<ActiveModel[]>("/api/models/active"),
  ingestMarketData: (symbol: string, start: string, end: string, refreshExisting = false, provider: HistoricalDataProvider = "alpaca") =>
    request<MarketDataIngestionRequest>(`/api/market-data/${encodeURIComponent(symbol)}/ingest?start=${start}&end=${end}&refresh_existing=${refreshExisting}&provider=${provider}`, { method: "POST" }),
  getMarketDataIngestion: (id: number, signal?: AbortSignal) =>
    request<MarketDataIngestion>(`/api/market-data/ingestions/${id}`, { signal }),
  listBacktests: (status?: BackgroundJobStatus, signal?: AbortSignal) => request<BacktestJob[]>(`/api/backtests${status ? `?status=${status}` : ""}`, { signal }),
  submitBacktest: (payload: { strategy_id: number; start: string; end: string; initial_cash: number; participation_rate: number; commission_bps: number; slippage_bps: number }) => request<{ id: number; status: "queued" }>("/api/backtests", { method: "POST", body: JSON.stringify(payload) }),
  getBacktestResult: (id: number, signal?: AbortSignal) => request<BacktestArtifact>(`/api/backtests/${id}/result`, { signal }),
  compareBacktests: (run_ids: number[]) => request<{ verification_status: "descriptive"; rows: { job_id: number; run_id: string; strategy_id: number | null; strategy_version: number | null; parameters: Record<string, unknown>; strategy: Record<string, number | null>; benchmark_relative_return: number | null; tracking_error: number | null; information_ratio: number | null }[] }>("/api/backtests/compare", { method: "POST", body: JSON.stringify({ run_ids }) }),
  listPaperAccountReferences: () => request<PaperAccountReference[]>("/api/accounts"),
  listPaperTradingAccounts: () => request<PaperTradingAccount[]>("/api/paper-trading/accounts"),
  createPaperTradingAccount: (initial_cash_usd: number) => request<PaperTradingAccount>("/api/paper-trading/accounts", { method: "POST", body: JSON.stringify({ initial_cash_usd }) }),
  getPaperTradingAccount: (id: string) => request<PaperTradingAccountDetail>(`/api/paper-trading/accounts/${encodeURIComponent(id)}`),
  getPaperAccountTarget: (id: string) => request<SupervisedPaperTargetSnapshot | null>(`/api/paper-trading/accounts/${encodeURIComponent(id)}/target`),
  listSupervisedPaperSessions: (accountId: string) => request<SupervisedPaperSession[]>(`/api/paper-trading/sessions?account_id=${encodeURIComponent(accountId)}`),
  startSupervisedPaperSession: (account_id: string, strategy_id: number) => request<SupervisedPaperSession>("/api/paper-trading/sessions", { method: "POST", body: JSON.stringify({ account_id, strategy_id }) }),
  generateSupervisedPaperSignal: (sessionId: string | number, signal_session: string) => request<SupervisedPaperSession>(`/api/paper-trading/sessions/${encodeURIComponent(sessionId)}/signals`, { method: "POST", body: JSON.stringify({ signal_session }) }),
  stopSupervisedPaperSession: (sessionId: string | number) => request<SupervisedPaperSession>(`/api/paper-trading/sessions/${encodeURIComponent(sessionId)}/stop`, { method: "POST" }),
  getAlpacaPaperSnapshot: () => request<AlpacaPaperSnapshotResponse>("/api/paper-trading/alpaca/snapshot"),
  submitAlpacaPaperOrder: (id: string, payload: { client_order_id: string; symbol: string; side: "buy" | "sell"; quantity: number; signal_session: string }) => request<AlpacaPaperOrder>(`/api/paper-trading/alpaca/accounts/${encodeURIComponent(id)}/orders`, { method: "POST", body: JSON.stringify(payload) }),
  cancelAlpacaPaperOrder: (id: string, clientOrderId: string) => request<AlpacaPaperOrder>(`/api/paper-trading/alpaca/accounts/${encodeURIComponent(id)}/orders/${encodeURIComponent(clientOrderId)}/cancel`, { method: "POST" }),
  reconcileAlpacaPaperAccount: (id: string) => request<PaperOrderReconciliation>(`/api/paper-trading/alpaca/accounts/${encodeURIComponent(id)}/reconcile`, { method: "POST" }),
  stopAlpacaPaperAccount: (id: string) => request<PaperOrderActionResult>(`/api/paper-trading/alpaca/accounts/${encodeURIComponent(id)}/emergency-stop`, { method: "POST" }),
  clearAlpacaPaperStop: (id: string) => request<{ emergency_stop: false }>(`/api/paper-trading/alpaca/accounts/${encodeURIComponent(id)}/emergency-stop`, { method: "DELETE" }),
  submitPaperTradingOrder: (id: string, payload: { client_order_id: string; symbol: string; side: "buy" | "sell"; quantity: number; signal_session: string }) => request<PaperTradingOrder>(`/api/paper-trading/accounts/${encodeURIComponent(id)}/orders`, { method: "POST", body: JSON.stringify(payload) }),
  processPaperTradingOrders: (id: string) => request<PaperTradingAccountDetail>(`/api/paper-trading/accounts/${encodeURIComponent(id)}/process`, { method: "POST" }),
  cancelPaperTradingOrder: (id: string, clientOrderId: string) => request<PaperTradingOrder>(`/api/paper-trading/accounts/${encodeURIComponent(id)}/orders/${encodeURIComponent(clientOrderId)}/cancel`, { method: "POST" }),
  reconcilePaperTradingAccount: (id: string) => request<PaperOrderReconciliation>(`/api/paper-trading/accounts/${encodeURIComponent(id)}/reconcile`, { method: "POST" }),
  stopPaperTradingAccount: (id: string) => request<PaperOrderActionResult>(`/api/paper-trading/accounts/${encodeURIComponent(id)}/emergency-stop`, { method: "POST" }),
  clearPaperTradingStop: (id: string) => request<{ emergency_stop: false }>(`/api/paper-trading/accounts/${encodeURIComponent(id)}/emergency-stop`, { method: "DELETE" }),
};
