# QuantLab implementation tracker

This tracker preserves the original 92 task IDs and requirements. Check a task only after its acceptance criteria pass; partial code remains pending. The corrected execution model is recorded in [DECISIONS.md](DECISIONS.md).

# Complete Incremental Implementation Backlog

Implement the following 92 tasks, splitting individual tasks further when appropriate.

## Milestone A — Local Development and Colab Compute

- [x] **T001:** Initialize the Git repository and monorepo structure.
  - Allocation: Source, dependency, notebook, and Git work is done locally. Colab runs installs, meaningful setup checks, and Linux verification; macOS ARM64 checks cover platform compatibility.
- [x] **T002:** Configure Python dependency management and linting.
  - Allocation: Source, dependency, notebook, and Git work is done locally. Colab runs installs, meaningful setup checks, and Linux verification; macOS ARM64 checks cover platform compatibility.
- [x] **T003:** Configure Next.js, TypeScript, and pnpm.
  - Allocation: Source, dependency, notebook, and Git work is done locally. Colab runs installs, meaningful setup checks, and Linux verification; macOS ARM64 checks cover platform compatibility.
- [x] **T004:** Create the Colab environment setup notebook.
  - Allocation: Source, dependency, notebook, and Git work is done locally. Colab runs installs, meaningful setup checks, and Linux verification; macOS ARM64 checks cover platform compatibility.
- [ ] **T005:** Install Python, Node.js, and browser-testing dependencies in Colab.
  - Allocation: Source, dependency, notebook, and Git work is done locally. Colab runs installs, meaningful setup checks, and Linux verification; macOS ARM64 checks cover platform compatibility.
  - Progress: The notebook pins Python, Node.js, uv, pnpm, and Playwright and installs Chromium system dependencies; fresh Colab execution remains pending.
- [ ] **T006:** Implement persistent Git synchronization.
  - Allocation: Source, dependency, notebook, and Git work is done locally. Colab runs installs, meaningful setup checks, and Linux verification; macOS ARM64 checks cover platform compatibility.
  - Progress: Source sync requires the read-only `QUANTLAB_GITHUB_TOKEN` Secret, validates branch/tag/full-SHA refs before fetch, verifies a requested full SHA against the fetched commit, and exposes the resolved commit as `QUANTLAB_SOURCE_REVISION`. Training outputs record that SHA, and Drive persistence rejects symlinked artifacts. Fresh-runtime Linux verification remains pending.
- [x] **T007:** Configure backend and frontend test commands.
  - Allocation: Source, dependency, notebook, and Git work is done locally. Colab runs installs, meaningful setup checks, and Linux verification; macOS ARM64 checks cover platform compatibility.
- [ ] **T008:** Create reproducible synthetic datasets and test fixtures.
  - Allocation: Source, dependency, notebook, and Git work is done locally. Colab runs installs, meaningful setup checks, and Linux verification; macOS ARM64 checks cover platform compatibility.
  - Progress: A deterministic shared-core daily-bar generator and local tests are implemented; Colab/Linux verification remains pending.
- [x] **T009:** Create task, decision, and handoff tracking.
  - Allocation: Source, dependency, notebook, and Git work is done locally. Colab runs installs, meaningful setup checks, and Linux verification; macOS ARM64 checks cover platform compatibility.
- [ ] **T010:** Verify the complete setup from a fresh Colab runtime.
  - Allocation: Source, dependency, notebook, and Git work is done locally. Colab runs installs, meaningful setup checks, and Linux verification; macOS ARM64 checks cover platform compatibility.
  - Progress: Added a reproducible Colab notebook with pinned Python, Node, uv, and pnpm versions, private-repository sync through the read-only `QUANTLAB_GITHUB_TOKEN` Secret, optional shared-core HPO, and a sizable deterministic synthetic backtest. The notebook currently has no Secrets saved. No source was synced, so fresh-runtime Linux verification has not run.

**Gate A:** Colab can build and test the project without using the user's Mac.
  - Verification allocation: Source, dependency, notebook, and Git work is done locally. Colab runs installs, meaningful setup checks, and Linux verification; macOS ARM64 checks cover platform compatibility.

## Milestone B — Local Application Foundation

- [x] **T011:** Initialize FastAPI and typed configuration.
  - Allocation: Implement locally. Run API, static-serving, and Linux integration checks in Colab; use macOS ARM64 CI and targeted Mac acceptance for platform behavior.
- [x] **T012:** Implement SQLite database models.
  - Allocation: Implement locally. Run API, static-serving, and Linux integration checks in Colab; use macOS ARM64 CI and targeted Mac acceptance for platform behavior.
- [x] **T013:** Implement database migrations.
  - Allocation: Implement locally. Run API, static-serving, and Linux integration checks in Colab; use macOS ARM64 CI and targeted Mac acceptance for platform behavior.
- [x] **T014:** Implement persistent local application storage paths.
  - Allocation: Implement locally. Run API, static-serving, and Linux integration checks in Colab; use macOS ARM64 CI and targeted Mac acceptance for platform behavior.
- [ ] **T015:** Initialize the Next.js frontend and shared UI components.
  - Allocation: Implement locally. Run API, static-serving, and Linux integration checks in Colab; use macOS ARM64 CI and targeted Mac acceptance for platform behavior.
  - Progress: Added a shared section-heading component and replaced repeated heading markup across the dashboard, strategy, market-data, backtesting, portfolio, paper-trading, settings, and research/model panels. Existing heading IDs, anchor target, accessible section names, labels, and aside controls are preserved; Colab typecheck/build remains pending.
- [ ] **T016:** Implement the typed frontend/API client.
  - Allocation: Implement locally. Run API, static-serving, and Linux integration checks in Colab; use macOS ARM64 CI and targeted Mac acceptance for platform behavior.
  - Progress: Aligned health, partial strategy-update, and backtest lifecycle response types with FastAPI contracts; backtest and ingestion jobs now share the queued/running/completed/failed union, and submission is typed as queued. Frontend typecheck and Colab/Linux integration verification remain pending.
- [x] **T017:** Configure static frontend export and FastAPI serving.
  - Allocation: Implement locally. Run API, static-serving, and Linux integration checks in Colab; use macOS ARM64 CI and targeted Mac acceptance for platform behavior.
- [x] **T018:** Implement local service startup, health checks, and graceful shutdown.
  - Allocation: Implement locally. Run API, static-serving, and Linux integration checks in Colab; use macOS ARM64 CI and targeted Mac acceptance for platform behavior.

**Gate B:** A single local server can serve the compiled frontend and working API. Verify the server architecture in Colab.
  - Verification allocation: Implement locally. Run API, static-serving, and Linux integration checks in Colab; use macOS ARM64 CI and targeted Mac acceptance for platform behavior.

## Milestone C — Market Data Infrastructure

- [x] **T019:** Define instrument, universe, and data schemas.
  - Allocation: Implement schemas and adapters locally. Run ingestion, preprocessing, larger fixtures, and integration checks in Colab; retain ARM64 dependency checks.
- [x] **T020:** Implement a deterministic market-data fixture provider.
  - Allocation: Implement schemas and adapters locally. Run ingestion, preprocessing, larger fixtures, and integration checks in Colab; retain ARM64 dependency checks.
- [ ] **T021:** Implement a free historical market-data adapter.
  - Allocation: Implement schemas and adapters locally. Run ingestion, preprocessing, larger fixtures, and integration checks in Colab; retain ARM64 dependency checks.
  - Progress: Tiingo EOD adapter exists, but Starter/trial terms prohibit persistent storage of source and derived data. Free Alpaca Basic and Alpha Vantage terms do not explicitly grant durable storage. Alpha Vantage's raw daily endpoint limits free keys to the latest 100 records while full history is premium, and its daily-adjusted endpoint is premium, so the free API cannot meet the 200-session inference warmup or multi-year backtest inputs. Market Data's free plan offers one year of historical data at 24-hour delay, but its terms require deletion at subscription end and do not clearly grant durable local storage or derived-data retention; it also restricts altering/adapting data. The API fails closed unless an operator attests the active Tiingo plan permits retention; a compliant free provider and Colab/Linux verification remain pending.
- [ ] **T022:** Implement Parquet storage and DuckDB queries.
  - Allocation: Implement schemas and adapters locally. Run ingestion, preprocessing, larger fixtures, and integration checks in Colab; retain ARM64 dependency checks.
  - Progress: Local DuckDB/Parquet storage and unit coverage pass; same-provider revisions replace stored snapshots while provider/license mismatches fail closed. Colab/Linux verification remains pending.
- [ ] **T023:** Implement incremental market-data ingestion.
  - Allocation: Implement schemas and adapters locally. Run ingestion, preprocessing, larger fixtures, and integration checks in Colab; retain ARM64 dependency checks.
  - Progress: Ingestion backfills missing XNYS sessions, overlaps the latest stored session, refreshes the requested range when corporate actions change, and validates provider rows. Focused Mac tests and Ruff pass; Colab/Linux verification remains pending.
- [ ] **T024:** Implement data-quality checks.
  - Allocation: Implement schemas and adapters locally. Run ingestion, preprocessing, larger fixtures, and integration checks in Colab; retain ARM64 dependency checks.
  - Progress: Missing, duplicate, and unexpected sessions are checked against caller-supplied expected sessions; Colab verification remains pending.
- [ ] **T025:** Implement corporate-action handling.
  - Allocation: Implement schemas and adapters locally. Run ingestion, preprocessing, larger fixtures, and integration checks in Colab; retain ARM64 dependency checks.
  - Progress: Local Tiingo mapping and DuckDB/Parquet persistence preserve raw and adjusted OHLCV plus ex-date dividend/split fields; new or revised actions trigger a requested-range refresh. The shared-core ledger applies split and dividend cashflows from raw bars before session fills without using adjusted prices. Colab verification remains pending.
- [ ] **T026:** Implement provider provenance and data-licensing metadata.
  - Allocation: Implement schemas and adapters locally. Run ingestion, preprocessing, larger fixtures, and integration checks in Colab; retain ARM64 dependency checks.
  - Progress: Provider/license metadata persists and conflicting provenance is rejected. D-040 blocks default Tiingo persistence on Starter/trial terms; eligible retention or a compliant free source remains unresolved. Colab/Linux verification remains pending.
- [ ] **T027:** Implement historical data retrieval APIs.
  - Allocation: Implement schemas and adapters locally. Run ingestion, preprocessing, larger fixtures, and integration checks in Colab; retain ARM64 dependency checks.
  - Progress: Local read-from-store and Tiingo ingestion endpoints use the shared core package and resolve credentials from environment overrides or macOS Keychain; persistent ingestion requires an explicit retention attestation and runs as a durable background job with a safe status route. Mock API coverage passes locally; Colab/Linux verification remains pending.

**Gate C:** Historical data can be acquired, validated, stored, and queried reliably.
  - Verification allocation: Implement schemas and adapters locally. Run ingestion, preprocessing, larger fixtures, and integration checks in Colab; retain ARM64 dependency checks.

## Milestone D — Backtesting Engine

- [ ] **T028:** Implement exchange-calendar handling.
  - Allocation: Implement financial logic locally. Run large historical backtests and expensive quantitative suites in Colab; use small deterministic checks and ARM64 compatibility verification on Mac.
  - Progress: Shared-core XNYS helpers use `exchange_calendars` for inclusive sessions, membership, and strict neighbors; focused tests pass on macOS ARM64. Colab/Linux verification remains pending.
- [ ] **T029:** Implement point-in-time feature generation.
  - Allocation: Implement financial logic locally. Run large historical backtests and expensive quantitative suites in Colab; use small deterministic checks and ARM64 compatibility verification on Mac.
  - Progress: Shared-core causal features, complete-row eligibility ranks, and exact rolling-formula coverage pass focused tests and Ruff on macOS ARM64. Colab/Linux verification remains pending.
- [ ] **T030:** Implement the momentum baseline strategy.
  - Allocation: Implement financial logic locally. Run large historical backtests and expensive quantitative suites in Colab; use small deterministic checks and ARM64 compatibility verification on Mac.
  - Progress: Shared-core five-session asset, SPY, and excess-return forecasts from 20-session momentum pass focused tests and Ruff on macOS ARM64. Colab/Linux verification remains pending.
- [ ] **T031:** Implement equal-weight portfolio allocation.
  - Allocation: Implement financial logic locally. Run large historical backtests and expensive quantitative suites in Colab; use small deterministic checks and ARM64 compatibility verification on Mac.
  - Progress: Shared-core equal-weight targets cap selected symbols and retain the remainder as explicit cash. Focused edge-case tests and Ruff pass on macOS ARM64. Colab/Linux verification remains pending.
- [ ] **T032:** Implement signals and trading events.
  - Allocation: Implement financial logic locally. Run large historical backtests and expensive quantitative suites in Colab; use small deterministic checks and ARM64 compatibility verification on Mac.
  - Progress: Shared-core weekly rebalance events use absolute-return threshold gating, next-session execution dates, capped weights, explicit cash, and XNYS-session validation. The focused event, allocation, and calendar suite passes on macOS ARM64; Colab/Linux verification remains pending.
- [ ] **T033:** Implement simulated order submission and fills.
  - Allocation: Implement financial logic locally. Run large historical backtests and expensive quantitative suites in Colab; use small deterministic checks and ARM64 compatibility verification on Mac.
  - Progress: Shared-core simulated orders validate stable caller IDs and XNYS signal dates, fill deterministically at the next session's raw open, and cap fractional fills at 1% of reported daily volume by default. Focused tests and Ruff pass on macOS ARM64; Colab/Linux verification remains pending.
- [ ] **T034:** Implement the portfolio ledger.
  - Allocation: Implement financial logic locally. Run large historical backtests and expensive quantitative suites in Colab; use small deterministic checks and ARM64 compatibility verification on Mac.
  - Progress: Shared-core immutable long-only ledger applies validated simulated fills with fees, replay protection, cash journal, and raw-mark equity. Focused tests and Ruff pass on macOS ARM64; Colab/Linux verification remains pending.
- [ ] **T035:** Implement split and dividend accounting.
  - Allocation: Implement financial logic locally. Run large historical backtests and expensive quantitative suites in Colab; use small deterministic checks and ARM64 compatibility verification on Mac.
  - Progress: Shared-core ledger applies raw ex-date splits before dividends with replay protection, including zero-position actions. Added a regression proving the split-adjusted prior holding receives the dividend while a same-session purchase does not. Focused tests and Ruff pass on macOS ARM64; Colab/Linux verification remains pending.
- [ ] **T036:** Implement transaction-cost modeling.
  - Allocation: Implement financial logic locally. Run large historical backtests and expensive quantitative suites in Colab; use small deterministic checks and ARM64 compatibility verification on Mac.
  - Progress: Shared-core explicit commission and slippage rates estimate separate costs on filled raw notional and return their total for ledger fees. Focused tests and Ruff pass on macOS ARM64; Colab/Linux verification remains pending.
- [ ] **T037:** Implement the historical backtesting loop.
  - Allocation: Implement financial logic locally. Run large historical backtests and expensive quantitative suites in Colab; use small deterministic checks and ARM64 compatibility verification on Mac.
  - Contract: Follow D-017 for close-sized next-open orders, split-adjusted pending quantities, sells-first execution, proportional cash affordability clipping, raw marks, and fail-closed missing bars.
  - Progress: Shared-core event-driven backtest sizes from signal-close marks, applies actions before volume-capped next-open fills, scales buys for cash and costs, and marks raw closes. Added an optional 41-symbol, 2011–2024 synthetic Colab run with reproducible seed, source revision, and input-bar fingerprint; it does not persist raw bars and is not market evidence. Six focused tests and Ruff pass on macOS ARM64; Colab/Linux verification remains pending.
- [ ] **T038:** Implement benchmark calculation and performance metrics.
  - Allocation: Implement financial logic locally. Run large historical backtests and expensive quantitative suites in Colab; use small deterministic checks and ARM64 compatibility verification on Mac.
  - Contract: Align SPY adjusted-close total return with D-018 daily portfolio snapshots and report the explicit return, risk, drawdown, and short-sample conventions.
  - Progress: Shared-core analysis aligns adjusted-close-only SPY equity to exact snapshots and reports total return/CAGR, volatility, Sharpe, Sortino, drawdown, Calmar, turnover, exposure, FIFO win rate (fees, dividends, and splits), net P/L, and SPY-relative return, tracking error, and information ratio. The artifact store recomputes these values from the result and SPY bars; the UI labels and formats the metrics. Seventeen focused core/store/training-fixture tests and Ruff pass locally on macOS ARM64. Colab/Linux and frontend build/browser verification remain pending.
- [ ] **T039:** Implement backtest persistence and reproducibility manifests.
  - Allocation: Implement financial logic locally. Run large historical backtests and expensive quantitative suites in Colab; use small deterministic checks and ARM64 compatibility verification on Mac.
  - Progress: Shared-core artifact store writes atomic canonical JSON with manifest-derived IDs, result/metrics journals, constrained run parameters, safe provenance labels, input-bar fingerprints, and validated T037 fill IDs; raw bars and arbitrary metadata are excluded. Focused tests and Ruff pass on macOS ARM64; Colab/Linux verification remains pending.
- [ ] **T040:** Implement deterministic financial invariant tests.
  - Allocation: Implement financial logic locally. Run large historical backtests and expensive quantitative suites in Colab; use small deterministic checks and ARM64 compatibility verification on Mac.
  - Progress: Added a deterministic end-to-end accounting invariant covering signal-close sizing, next-open fill costs, split/dividend journal entries, raw-close equity, nonnegative cash/positions, and reversed-input order. The focused local test passes; Colab/Linux verification remains pending.

**Gate D:** A complete synthetic backtest produces mathematically correct results. No look-ahead or accounting defects remain.
  - Verification allocation: Implement financial logic locally. Run large historical backtests and expensive quantitative suites in Colab; use small deterministic checks and ARM64 compatibility verification on Mac.

## Milestone E — Working Web Interface

- [ ] **T041:** Build the responsive application shell and navigation.
  - Allocation: Implement UI and API code locally. Run full builds, browser workflows, and frontend/backend integration in Colab; verify Mac startup and browser acceptance on ARM64.
  - Progress: Mobile Overview/Strategies links now navigate by section hash and share the active state with desktop navigation, including `aria-current` and visible keyboard focus. Colab build/browser verification and Mac browser acceptance remain pending. The desktop breadcrumb now follows the active navigation section.
- [ ] **T042:** Build the Dashboard.
  - Allocation: Implement UI and API code locally. Run full builds, browser workflows, and frontend/backend integration in Colab; verify Mac startup and browser acceptance on ARM64.
  - Progress: Overview lists persisted backtests and loads the newest completed run's equity curve, final equity, strategy/SPY return, annualized volatility, Sharpe, and drawdown. Activity now reads experiment/import records, active inference models, the strategy used by the latest completed run, and local simulated-account status plus recent aggregate fills. Reported training results and model provenance remain explicitly unverified; the UI does not invent a global active strategy or imply live-money trading. Colab build, browser integration, and Mac acceptance remain pending.
- [ ] **T043:** Build the Market Data page.
  - Allocation: Implement UI and API code locally. Run full builds, browser workflows, and frontend/backend integration in Colab; verify Mac startup and browser acceptance on ARM64.
  - Progress: The page reads persisted bars and makes Tiingo ingestion explicit, shows OHLCV, provider/license, coverage, corporate actions, and distinguishes labeled synthetic/test data. Added an explicit deterministic synthetic-demo action that preflights existing bars and strategy-name conflicts, saves a baseline strategy with complete XNYS eligibility and D-004's 20% position cap, and preselects its dates for backtesting; records are labeled `synthetic` / `generated`, and benchmark bars are included. Added a read-only XNYS-session quality endpoint for missing, duplicate, and unexpected sessions, plus a shared-core SHA-256 fingerprint of stored bar content; the UI shows the report and expandable missing dates. The fingerprint does not imply provider revision, freshness, or source authentication. Focused API/core tests, Ruff, and diff checks pass locally on macOS ARM64; frontend typecheck/build, Colab/Linux integration, and browser acceptance remain pending.
- [x] **T044:** Implement persistent strategy CRUD APIs.
  - Allocation: Implement UI and API code locally. Run full builds, browser workflows, and frontend/backend integration in Colab; verify Mac startup and browser acceptance on ARM64.
- [ ] **T045:** Build the Strategies page.
  - Allocation: Implement UI and API code locally. Run full builds, browser workflows, and frontend/backend integration in Colab; verify Mac startup and browser acceptance on ARM64.
  - Progress: Strategies supports persisted create/edit/duplicate/archive and JSON config versioning; API responses and the list expose the current config version. Baseline configs supply threshold, max weight, and explicit per-session eligibility to submitted backtests; ML strategy parameters are not integrated. Focused strategy API tests pass locally; Colab browser and Mac acceptance remain pending.
- [ ] **T046:** Implement local background backtesting jobs.
  - Allocation: Implement UI and API code locally. Run full builds, browser workflows, and frontend/backend integration in Colab; verify Mac startup and browser acceptance on ARM64.
  - Progress: SQLite-backed queued jobs snapshot a validated strategy version, run through the shared quantitative core, persist artifact IDs, expose status, and fail closed on missing point-in-time membership or bars. The same worker serializes durable market-data ingestion jobs and marks interrupted runs failed on restart. Focused API tests and the macOS ARM64 server/persistence/shutdown smoke check pass; Colab/Linux integration and browser acceptance remain pending.
- [ ] **T047:** Build the Backtesting page with interactive charts and trade history.
  - Allocation: Implement UI and API code locally. Run full builds, browser workflows, and frontend/backend integration in Colab; verify Mac startup and browser acceptance on ARM64.
  - Progress: Added a Backtesting workspace with saved-strategy/date/cost inputs, persisted job history, hover details on equity/drawdown charts, metrics, and fill history. `git diff --check` passes; frontend typecheck and Colab/Mac browser acceptance remain pending.
- [ ] **T048:** Implement job progress, error handling, and result export.
  - Allocation: Implement UI and API code locally. Run full builds, browser workflows, and frontend/backend integration in Colab; verify Mac startup and browser acceptance on ARM64.
  - Progress: Added bounded newest-first job history, completed-result retrieval, sanitized job errors, polling, and JSON export; non-completed jobs do not expose results. Focused API tests and Ruff pass locally; frontend typecheck, Colab/Linux browser integration, and Mac browser acceptance remain pending.
- [ ] **T049:** Verify the complete strategy-to-backtest browser workflow.
  - Allocation: Implement UI and API code locally. Run full builds, browser workflows, and frontend/backend integration in Colab; verify Mac startup and browser acceptance on ARM64.
  - Progress: The synthetic demo now supplies local data and a baseline strategy to exercise this flow without a licensed dataset. Full browser execution remains pending because frontend dependencies are unavailable locally and the Colab Secret is not configured.

**Gate E:** The user can create a strategy and run a functional backtest entirely through the local web application.
  - Verification allocation: Implement UI and API code locally. Run full builds, browser workflows, and frontend/backend integration in Colab; verify Mac startup and browser acceptance on ARM64.

## Milestone F — Machine Learning and Colab Training

- [x] **T050:** Implement executable-horizon training labels.
  - Allocation: Implement features, labels, training code, and transfer contracts locally. Run training, tuning, large evaluations, and Linux parity tests in Colab; verify portable inference on macOS ARM64.
- [ ] **T051:** Implement leakage-safe preprocessing.
  - Allocation: Implement features, labels, training code, and transfer contracts locally. Run training, tuning, large evaluations, and Linux parity tests in Colab; verify portable inference on macOS ARM64.
  - Progress: Shared-core standardization fits population statistics on the supplied training partition, requires the exact feature-only schema, rejects non-finite inputs, and handles constant columns. Focused local tests pass; Colab parity remains pending.
- [ ] **T052:** Implement chronological train/validation/test splitting.
  - Allocation: Implement features, labels, training code, and transfer contracts locally. Run training, tuning, large evaluations, and Linux parity tests in Colab; verify portable inference on macOS ARM64.
  - Progress: Shared-core splitting now partitions whole XNYS dates chronologically and purges overlapping five-session labels by exchange-calendar distance. Focused local tests and Ruff pass; Colab verification remains pending.
- [ ] **T053:** Implement Ridge regression.
  - Allocation: Implement features, labels, training code, and transfer contracts locally. Run training, tuning, large evaluations, and Linux parity tests in Colab; verify portable inference on macOS ARM64.
  - Progress: Shared-core Ridge uses train-only scaling, fits finite absolute-return targets (including negative realized returns), and predicts without refitting. Focused local tests and Ruff pass; Colab parity and macOS ARM64 inference remain pending.
- [ ] **T054:** Implement LightGBM regression.
  - Allocation: Implement features, labels, training code, and transfer contracts locally. Run training, tuning, large evaluations, and Linux parity tests in Colab; verify portable inference on macOS ARM64.
  - Progress: Shared-core LightGBM uses deterministic single-threaded CPU training, validates feature schema and targets, predicts without refitting, and saves/loads portable text models with schema checks. Focused tests, Ruff, and the macOS ARM64 model-load smoke check pass; Colab parity remains pending.
- [ ] **T055:** Implement bounded hyperparameter search.
  - Allocation: Implement features, labels, training code, and transfer contracts locally. Run training, tuning, large evaluations, and Linux parity tests in Colab; verify portable inference on macOS ARM64.
  - Progress: Shared-core search accepts explicit train/validation partitions, caps requests at 16 candidates, ranks by validation MSE with stable candidate-order tie-breaking, records trial settings/scores, and applies the job's deterministic seed. The Colab upload cell calls the shared runner and labels validation MSE as model-selection-only; final holdout observations are excluded. Focused search tests and Ruff pass locally; Colab parity remains pending.
- [ ] **T056:** Implement walk-forward validation.
  - Allocation: Implement features, labels, training code, and transfer contracts locally. Run training, tuning, large evaluations, and Linux parity tests in Colab; verify portable inference on macOS ARM64.
  - Progress: Added five expanding purged folds over the first 85% of supplied XNYS sessions, with the final 15% held out and not returned to callers. Validation dates now stop far enough before holdout that their five-session labels cannot consume holdout openings. Focused local split tests and Ruff pass; Colab/model-evaluation parity remains pending.
- [ ] **T057:** Implement experiment tracking and artifact metadata.
  - Allocation: Implement features, labels, training code, and transfer contracts locally. Run training, tuning, large evaluations, and Linux parity tests in Colab; verify portable inference on macOS ARM64.
  - Progress: Added a SQLite/Alembic append-only registry keyed by SHA-256 of canonical, bounded, strictly validated dataset-manifest JSON. Research / Models registers the selected manifest before exporting its training job. Added a size-limited result import that requires the content-addressed `.qmodel` to exist, revalidates bundle integrity, matches job/settings/model/MSE and registered manifest/file hashes, then stores an idempotent immutable record keyed by artifact SHA. The record and UI remain explicitly unverified: hashes do not prove Colab execution, actual input-file contents, licensing, truthful row counts, or truthful metrics. Focused trust-boundary tests were added but not run; Colab/Linux integration remains pending.
- [ ] **T058:** Implement reproducible Colab training bundles.
  - Allocation: Implement features, labels, training code, and transfer contracts locally. Run training, tuning, large evaluations, and Linux parity tests in Colab; verify portable inference on macOS ARM64.
  - Progress: Added a shared-core runner over immutable `bars.parquet` and point-in-time `eligibility.parquet` inputs. It verifies the job-bound v2 manifest and file hashes, validates Parquet types/nulls, requires complete train and validation labels, requires dated affirmative reviews for source retention, derived-artifact storage, and cloud processing, respects the job seed, trains only on the declared train partition, reports validation MSE, exports a portable model and result JSON linked to the manifest and input hashes, and rejects holdout observations. The Colab notebook validates the training/comparison provenance before publishing outputs and includes optional bounded HPO through a shared runner using the same train/validation checks; selection scores remain unverified diagnostics. The rights review is an operator attestation and does not verify provider terms or plan. Twenty-three focused training/job/bundle tests and the notebook-cell fixture pass; Ruff/format checks pass; GitHub macOS ARM64 workflow run [#53](https://github.com/brendonwang/QuantLab/actions/runs/38157826176) passes. Colab execution remains pending because no eligible real dataset is approved and fresh Colab source sync is unverified.
- [ ] **T059:** Implement portable model exports and reference predictions.
  - Allocation: Implement features, labels, training code, and transfer contracts locally. Run training, tuning, large evaluations, and Linux parity tests in Colab; verify portable inference on macOS ARM64.
  - Progress: Shared core exports Ridge coefficients/preprocessing and LightGBM text models in bounded checksummed bundles with feature/target/software metadata, the validated T058 training job, validation MSE, and reference predictions. The training runner now produces this bundle and a result JSON from verified input files. Export/import checks model settings and seed against the job, validates checksums and prediction parity, and uses no pickle or archive extraction. Local smoke and GitHub macOS ARM64 workflow run #50 pass model loading and prediction parity; Colab-trained artifact transfer remains pending until an eligible real dataset and fresh Colab source sync is available. Checksums detect corruption, not authorship.
- [ ] **T060:** Build the Research / Models page.
  - Allocation: Implement the frontend and API client locally. Run frontend typecheck/build and Linux API/browser integration in Colab; verify the local app and ARM64 dependencies on macOS.
  - Progress: Added experiment history and model registry/import views over the existing APIs. Experiments and model provenance remain visibly unverified, bundle integrity is labeled separately, and registration/activation require explicit actions. Added a local exporter that checks the selected dataset manifest and rights-review fields, then downloads a canonical training-job JSON without starting a remote run. Frontend typecheck/build and browser integration remain pending because frontend dependencies are unavailable locally and fresh Colab source sync has not been verified; macOS browser acceptance remains pending. Added a forecast-only local inference control that calls the existing API with an explicit registered artifact, XNYS session, eligible universe, and eligibility source; frontend typecheck/build, Colab/Linux integration, and browser acceptance remain pending.
- [ ] **T061:** Implement model comparison and robustness reports.
  - Allocation: Implement features, labels, training code, and transfer contracts locally. Run training, tuning, large evaluations, and Linux parity tests in Colab; verify portable inference on macOS ARM64.
  - Progress: Added the shared-core comparison producer and wired the Colab training/export notebook to validate its job, manifest, input hashes, license attestation including explicit cloud-processing attestation, v2 format, and unverified status before staging `model-comparison.json`. It compares matched session/symbol rows across five purged development folds and does not evaluate the final holdout; reports include per-fold and pooled MSE/MAE, paired momentum deltas, and best/median/worst fold errors and spread. The API persists size-limited, schema-checked, content-addressed reports; Research / Models displays them as unverified diagnostics without model promotion. The local notebook-fixture regression passes; Linux Colab acceptance remains pending.

**Gate F:** Training runs in Colab, produces valid portable models, and exports results that the local app can import and display.
  - Verification allocation: Implement features, labels, training code, and transfer contracts locally. Run training, tuning, large evaluations, and Linux parity tests in Colab; verify portable inference on macOS ARM64.

## Milestone G — Portfolio Optimization

- [ ] **T062:** Define expected-return and covariance contracts.
  - Allocation: Implement optimizer and constraints locally. Run large optimization/backtest scenarios in Colab; verify bounded portfolio behavior and ARM64 dependencies on Mac.
  - Progress: Added immutable shared-core contracts for five-session absolute-return forecasts and unannualized five-session covariance. They enforce XNYS signal dates, sorted normalized symbols, finite values, symmetric positive semidefinite risk, and matching session/universe; Colab integration remains pending.
- [ ] **T063:** Implement regularized covariance estimation.
  - Allocation: Implement optimizer and constraints locally. Run large optimization/backtest scenarios in Colab; verify bounded portfolio behavior and ARM64 dependencies on Mac.
  - Progress: Added shared-core adjusted-open covariance estimation over 252 trailing non-overlapping five-session returns, with neutral-action raw-price fallback and OAS shrinkage. It ignores post-signal and out-of-universe bars, fails closed on missing or mixed-basis inputs, and returns an unannualized contract. Focused tests/Ruff pass locally; Colab parity remains pending.
- [ ] **T064:** Implement the CVXPY optimizer.
  - Allocation: Implement optimizer and constraints locally. Run large optimization/backtest scenarios in Colab; verify bounded portfolio behavior and ARM64 dependencies on Mac.
  - Progress: Added the shared-core CVXPY mean-variance optimizer with explicit positive risk aversion, D-004's 20% per-ETF default cap, residual cash, and fail-closed non-optimal solver handling. Four focused tests, Ruff, lock validation, and the ARM64 optimizer smoke pass; Colab scenarios remain pending.
- [ ] **T065:** Implement position, cash, liquidity, and concentration constraints.
  - Allocation: Implement optimizer and constraints locally. Run large optimization/backtest scenarios in Colab; verify bounded portfolio behavior and ARM64 dependencies on Mac.
  - Progress: Extended the shared-core optimizer with signal-session-aligned current weights, explicit turnover and transaction-cost penalties, per-symbol caps, a minimum cash reserve, 20-session mean raw dollar-volume participation limits, and point-in-time sector look-through constraints. Eleven focused tests, Ruff, and macOS ARM64 workflow run #34 pass; Colab optimization scenarios remain pending.
- [ ] **T066:** Implement safe optimization failure handling.
  - Allocation: Implement optimizer and constraints locally. Run large optimization/backtest scenarios in Colab; verify bounded portfolio behavior and ARM64 dependencies on Mac.
  - Progress: Non-optimal statuses, infeasible constraints, unsafe outputs, and solver failures return no targets; raw CVXPY solver diagnostics are kept out of the public error message. Thirteen focused tests, Ruff, and macOS ARM64 workflow run #35 on `62af03d` pass; Colab scenarios remain pending.
- [ ] **T067:** Integrate portfolio optimization into backtests.
  - Allocation: Implement optimizer and constraints locally. Run large optimization/backtest scenarios in Colab; verify bounded portfolio behavior and ARM64 dependencies on Mac.
  - Progress: Added mean-variance strategy configuration and a signal-close allocator in shared core. It uses current ledger weights, threshold-qualified forecasts plus currently held names, seven-year covariance history, 20-session raw ADV, explicit costs/turnover/cash, optional per-symbol caps and point-in-time sector exposures; missing held forecasts or risk inputs fail closed. Effective targets and optimizer settings are included in artifact provenance. Thirty-five focused core/API tests and Ruff pass, as does the local macOS ARM64 smoke; GitHub ARM64 workflow run #36 passed. Colab/Linux integration remains pending because fresh Colab source sync has not been verified.
- [ ] **T068:** Build the Portfolio page and verify its values.
  - Allocation: Implement the page locally. Use Colab for frontend builds, browser integration, and large portfolio scenarios; verify the real app and ARM64 dependencies on Mac.
  - Progress: Added a Portfolio section showing the latest completed backtest's historical target weights and dates, allocation method, final equity/cash, and ending share quantities. It labels these as simulated history and does not imply live holdings or fabricate per-symbol values. The panel now requests completed jobs before the newest-first limit, so recent queued/failed jobs cannot hide an older completed run. A focused API test passes locally; browser/build and Colab/Linux verification remain pending.

**Gate G:** Model-driven portfolios respect all configured constraints and can be backtested through the UI.
  - Verification allocation: Implement optimizer and constraints locally. Run large optimization/backtest scenarios in Colab; verify bounded portfolio behavior and ARM64 dependencies on Mac.

## Milestone H — Local Inference and Paper Trading

- [ ] **T069:** Implement model import and artifact validation.
  - Allocation: Implement local inference and paper-trading behavior locally. Use Colab for expensive and cross-platform tests; keep paper execution local and Alpaca paper-only; verify Mac ARM64 compatibility.
  - Progress: Added a bounded `application/octet-stream` import route and shared-core content-addressed store. Bundles are validated before atomic persistence and revalidated on load; API results distinguish artifact integrity from unverified origin. The Research / Models file picker accepts Colab's `.qmodel` output. A real-bundle API import test and all five model-bundle tests pass on Mac ARM64; ARM64 workflow run #38 passed the model API checks and wheel build. Colab/Linux and frontend browser verification remain pending.
- [ ] **T070:** Implement portable local inference.
  - Allocation: Implement local inference and paper-trading behavior locally. Use Colab for expensive and cross-platform tests; keep paper execution local and Alpaca paper-only; verify Mac ARM64 compatibility.
  - Progress: Added shared-core inference from exact XNYS signal-session bars, with explicit point-in-time eligible symbols, the bundle's market benchmark, the existing feature schema, and the absolute next-open to open-after-five-session target. The API loads by content ID, requires a complete 200-session feature warmup and exact requested-session data, returns forecast-only values, and marks data freshness and user-supplied eligibility provenance unverified. Three core tests, four focused API tests, and the local macOS ARM64 smoke pass; ARM64 workflow run #38 passed the API checks. Colab/Linux verification remains pending. The Research / Models page now exposes this route as forecast-only and displays its predictions with provenance, eligibility, freshness, and no-orders status; frontend typecheck/build, Colab/Linux parity, and browser acceptance remain pending.
- [ ] **T071:** Implement feature-schema compatibility checks.
  - Allocation: Implement local inference and paper-trading behavior locally. Use Colab for expensive and cross-platform tests; keep paper execution local and Alpaca paper-only; verify Mac ARM64 compatibility.
  - Progress: Bundle loading checks the exact supported feature schema, and the inference path selects that ordered schema before prediction. Focused schema tests pass on the Mac; ARM64 workflow run #38 passed the model API checks. Linux prediction parity remains pending with Colab.
- [ ] **T072:** Implement cross-platform prediction parity tests.
  - Allocation: Implement local inference and paper-trading behavior locally. Use Colab for expensive and cross-platform tests; keep paper execution local and Alpaca paper-only; verify Mac ARM64 compatibility.
  - Progress: The portable Ridge bundle test now compares synthetic-feature predictions with a fixed reference vector at absolute tolerance 1e-10. The focused test and manual ARM64 workflow run #38 pass; Colab/Linux execution remains pending.
- [ ] **T073:** Implement versioned model registration.
  - Allocation: Implement local inference and paper-trading behavior locally. Use Colab for expensive and cross-platform tests; keep paper execution local and Alpaca paper-only; verify Mac ARM64 compatibility.
  - Progress: Added a SQLite registry keyed by artifact SHA with per-target registry versions and explicit append-only activation history. Registration and activation revalidate the local bundle; metadata comes from its manifest, publisher provenance stays unverified, and inference still requires an explicit artifact ID. Six focused API tests, Ruff, and diff checks pass locally; ARM64 workflow run #38 passed the model API checks. Colab/Linux verification remains pending.
- [ ] **T074:** Implement the broker abstraction.
  - Allocation: Implement local inference and paper-trading behavior locally. Use Colab for expensive and cross-platform tests; keep paper execution local and Alpaca paper-only; verify Mac ARM64 compatibility.
  - Progress: Added a frozen API-layer broker port with XNYS-timed fractional market-order requests and USD account, position, and order snapshots. Modes are limited to local simulation and Alpaca paper; acknowledged Alpaca orders require the provider order ID. Focused contract tests and Ruff pass locally; ARM64 workflow run #40 on `a69275b` passed the broker contract step. A Luna review also led to rejecting padded account IDs, covered by the local focused tests. Colab/Linux verification remains pending.
- [ ] **T075:** Implement persistent simulated paper-trading accounts.
  - Allocation: Implement local inference and paper-trading behavior locally. Use Colab for expensive and cross-platform tests; keep paper execution local and Alpaca paper-only; verify Mac ARM64 compatibility.
  - Progress: Added Alembic-backed SQLite accounts with server-generated UUIDs and explicit finite positive USD opening cash. Create/list/read APIs return local-simulation mode, initial cash/equity, and no positions; restart persistence, invalid opening balances, and the new migration head pass focused local checks and ARM64 workflow run #40. Colab/Linux verification remains pending.
- [ ] **T076:** Implement Alpaca paper-trading integration.
  - Allocation: Implement local inference and paper-trading behavior locally. Use Colab for expensive and cross-platform tests; keep paper execution local and Alpaca paper-only; verify Mac ARM64 compatibility.
  - Progress: Added an API-layer Alpaca paper adapter with a fixed paper origin, redirect protection, sanitized five-second transport, order lookup and cancellation, 500-order pagination, and normalized account/position/order snapshots. It submits only whole-share market-on-open orders after 19:00 ET on the signal date and maps them to the next XNYS session. Account-scoped API routes now expose paper-only submit, cancel, reconcile, emergency stop, and safe stop clearing; the snapshot also reports persisted local intents and stop state. Focused mocked lifecycle tests and Ruff pass locally. The existing ARM64 run #52 covered the adapter/snapshot code before these routes; this new slice still needs ARM64 CI, Colab/Linux, and browser verification. The Colab Secret is not yet present in the open notebook.
- [ ] **T077:** Implement idempotent order submission.
  - Allocation: Implement local inference and paper-trading behavior locally. Use Colab for expensive and cross-platform tests; keep paper execution local and Alpaca paper-only; verify Mac ARM64 compatibility.
  - Progress: Added API-layer durable broker order intents with Alembic `0006_broker_order_intents`, unique execution-mode/account/client-order scope, and a D-002 single-process lock. Exact duplicates return the stored snapshot; conflicting requests fail. Ambiguous/mismatched submissions are looked up before recovery, and unresolved outcomes remain unknown and are never resubmitted blindly. The Alpaca paper submit route now uses this primitive; focused tests verify duplicate and unknown-outcome behavior. ARM64 workflow run #42 on `d1b7e5e` passed the original primitive. Colab/Linux and ARM64 verification of the newly wired route remain pending.
- [ ] **T078:** Implement risk controls and order rejection.
  - Allocation: Implement local inference and paper-trading behavior locally. Use Colab for expensive and cross-platform tests; keep paper execution local and Alpaca paper-only; verify Mac ARM64 compatibility.
  - Progress: Shared-core pre-trade checks now gate Alpaca paper orders using the matched account/session, broker cash/equity and positions, open orders, exact-session local close bars, long-only sells, available cash after pending buys, whole-share quantity, and the 20% symbol cap. Missing data, unresolved intents, and outside-window requests fail closed; fresh rejections persist without a broker write. Close-based MOO estimates can still be exceeded by opening gaps or fees, so broker acceptance/fill is not guaranteed. Focused mocked lifecycle tests and Ruff pass locally; ARM64 run #43 covered the core before the new Alpaca API wiring. Colab/Linux and new-route ARM64 verification remain pending.
- [ ] **T079:** Implement broker reconciliation and emergency stop.
  - Allocation: Implement local inference and paper-trading behavior locally. Use Colab for expensive and cross-platform tests; keep paper execution local and Alpaca paper-only; verify Mac ARM64 compatibility.
  - Progress: Added API service functions and public Alpaca paper routes for account-scoped durable emergency stops, sanitized cancellation results, fail-closed reconciliation, and explicit safe clearing. Latches persist even when credentials are unavailable. Reconciliation/account mismatches latch the stop, and cancellation that remains active after a cancel request is reported unresolved and triggers best-effort stop cancellation. The focused selection passes (16 tests), Ruff, and `git diff --check`. ARM64 run #44 passed the earlier service functions; this route slice still needs ARM64 and Colab/Linux verification.
- [ ] **T080:** Build the Paper Trading page and verify the complete order lifecycle.
  - Allocation: Implement locally. Use Colab for API/frontend integration, browser regression, and substantial compute; verify persistence, startup, and ARM64 compatibility on macOS. Production paper execution stays local; external orders are Alpaca paper-only.
  - Progress: The local simulation retains its separate account/order/fill lifecycle. The Alpaca paper panel shows the connected account, positions, broker orders, durable intents, paper-only submit/cancel/reconcile controls, and account-scoped emergency stops; stop state remains visible while credentials are unavailable. Account details clear on selection change, and a request ID prevents late responses from restoring another account's positions or stop controls. The server enforces account scope, exact close data, shared pre-trade risk, durable idempotency, and fail-closed cancellation/reconciliation. Focused mocked API tests (16 selected) and Ruff pass locally for the server slice; this frontend fix passes `git diff --check`. Web typecheck could not run because pnpm dependency resolution failed with `ENOTFOUND`. Colab/Linux integration, browser verification, and ARM64 checks of this new slice remain pending.

**Gate H:** The local app can perform inference, generate signals, and operate a simulated paper account safely. External Alpaca verification is reported separately if credentials are unavailable.
  - Verification allocation: Implement local inference and paper-trading behavior locally. Use Colab for expensive and cross-platform tests; keep paper execution local and Alpaca paper-only; verify Mac ARM64 compatibility.

## Milestone I — Production Packaging and Product Completion

- [ ] **T081:** Implement the macOS installer and launcher.
  - Allocation: Implement packaging and operations locally. Build compatible static assets and run release integration in Colab; check ARM64 packaging in short CI and targeted Mac acceptance. Production runs on the Mac.
  - Progress: Added an Apple Silicon installer and start/stop `.command` launchers. It consumes the Colab-built `apps/web/out` assets, installs locked Python runtime dependencies without dev packages, and keeps app code in `~/Library/Application Support/QuantLab/app` separate from user data. The isolated staged-installer acceptance passed in ARM64 workflow [run #52](https://github.com/brendonwang/QuantLab/actions/runs/38154660376) and again on the local Mac, covering install/copy, startup, static serving, SQLite persistence across restart, and shutdown with temporary HOME/data. The local run used fixture HTML, not the production frontend bundle. Browser and Colab build verification remain pending; T084's installed launcher now uses the app's Python environment without invoking uv.
- [ ] **T082:** Implement the single-process/local-worker startup and shutdown workflow.
  - Allocation: Implement packaging and operations locally. Build compatible static assets and run release integration in Colab; check ARM64 packaging in short CI and targeted Mac acceptance. Production runs on the Mac.
  - Progress: Added an advisory lock held for the FastAPI lifetime before database recovery and worker startup, and serialized launcher start/stop commands to prevent competing processes from corrupting PID ownership. Startup allows up to 60 seconds for a cold import; a readiness timeout terminates and reaps the exact child process before clearing its PID file. Eight focused service tests pass locally on macOS ARM64, including cold readiness, timeout cleanup, second-instance rejection, lock release, and protection of unrelated PID files. Local staged-installer acceptance now also passes start/status, static serving, SQLite persistence across restart, and shutdown. GitHub macOS ARM64 workflow [run #46](https://github.com/brendonwang/QuantLab/actions/runs/38143011401) passed in 1m 15s, including the service lifecycle step. Colab/Linux verification remains pending. Shutdown waits for active backtest or ingestion work to finish; an unbounded wait avoids releasing the instance lock while that worker may still write to SQLite, DuckDB, or artifacts, but long jobs can delay stopping the service.
- [ ] **T083:** Build the production frontend bundle in Colab.
  - Allocation: Implement packaging and operations locally. Build compatible static assets and run release integration in Colab; check ARM64 packaging in short CI and targeted Mac acceptance. Production runs on the Mac.
  - Progress: No frontend bundle has been built yet. The Colab build cell checks that exported HTML references resolve within the static export, and a credential-free Linux browser smoke is wired to run after the build. The open notebook runtime is disconnected and no source has synced because the read-only repository Secret has not been added; build and browser verification remain pending.
- [ ] **T084:** Package the compiled frontend, backend, and runtime assets for macOS.
  - Allocation: Implement packaging and operations locally. Build compatible static assets and run release integration in Colab; check ARM64 packaging in short CI and targeted Mac acceptance. Production runs on the Mac.
  - Progress: Added a deterministic macOS ARM64 tarball builder for a committed Git revision plus a supplied validated static export. It bundles uv 0.11.14, records the source SHA and export hash, and omits secrets and development caches. The installer uses bundled uv or falls back to system uv for source checkouts; the installed launcher remains uv-independent. Homebrew `libomp` is an explicit runtime prerequisite: the installer now checks for it before copying files and directs users to `brew install libomp`; it is documented in the install instructions. A focused missing-prerequisite check is wired into the ARM64 workflow. macOS ARM64 workflow [run #57](https://github.com/brendonwang/QuantLab/actions/runs/38160405579) passed in 1m23, including package build/extract/install with uv absent from PATH, static serving, SQLite persistence across restart, and shutdown. This acceptance used fixture HTML and the runner's warmed dependency cache; production Colab assets, cold-install downloads, native-library relocation, and final artifact relocation remain unverified. The Python runtime is installed from the locked manifest during installation rather than bundled. Keep T084 open pending the Colab asset build and cold-install verification.
- [ ] **T085:** Implement Settings, logs, diagnostics, and storage management.
  - Allocation: Implement packaging and operations locally. Build compatible static assets and run release integration in Colab; check ARM64 packaging in short CI and targeted Mac acceptance. Production runs on the Mac.
  - Progress: Added a Settings view for application status/version, configured data path, available disk space, storage locations, bounded recent service log, provider readiness without exposing credentials, and local-paper risk assumptions. Settings can save/clear Tiingo and Alpaca paper credentials in macOS Keychain; environment variables override stored values for development, Colab, and CI, while credential writes fail closed off macOS. The local API limits credential mutation to loopback clients, and validation/error responses omit submitted values. Retention authorization remains a separate operator setting. Settings shows the existing offline CLI backup/restore commands, including the stopped-service requirement, archive location, and new-directory restore behavior. It also shows registered/active model counts and read-only Alpaca paper connection status, with links to the existing model and paper-trading flows. Storage sizes can be calculated on demand through a read-only endpoint over fixed managed paths; regular files are counted without following symlinks, and normal diagnostics do not scan stored data. The bounded log reader now opens the managed directory and regular log without following symlinks; its focused regression test passes on macOS ARM64. Added an editable local-paper per-symbol exposure limit from 0% through the hard shared-core 20% ceiling, stored in SQLite and seeded at 20%. Paper-order checks use the persisted limit; missing or invalid settings fail closed. Lowering the cap does not liquidate holdings or cancel accepted orders, and sells remain allowed under the shared risk rules. A confirmation-protected action now truncates only the fixed managed service.log; the API rejects symlink, hard-link, and non-regular targets. Other persistent data areas remain untouched. Cleanup for persistent data areas and direct Settings backup/reset controls remain incomplete; backup/restore is CLI-based. Focused credential/Settings API tests pass locally; Colab/Linux integration, frontend typecheck/build, and browser verification remain pending. Previously verified diagnostics behavior is documented above in ARM64 workflows [#55](https://github.com/brendonwang/QuantLab/actions/runs/38158831128) and [#56](https://github.com/brendonwang/QuantLab/actions/runs/38159060030).
- [ ] **T086:** Implement persistent backup and restore.
  - Allocation: Implement packaging and operations locally. Build compatible static assets and run release integration in Colab; check ARM64 packaging in short CI and targeted Mac acceptance. Production runs on the Mac.
  - Progress: Added offline CLI backup and restore for SQLite/WAL/SHM, market data, models, datasets, results, reports, exports, imports, and logs. Backup requires a stopped service and uses a pinned no-follow data root; restore validates ZIP paths and SHA-256 checksums, enforces size limits, and atomically publishes only to a new directory. Nine focused backup tests plus Ruff/format checks pass on macOS ARM64. Workflow [run #48](https://github.com/brendonwang/QuantLab/actions/runs/38145216221) passed in 1m14s, including backup/restore, macOS compatibility, service lifecycle, inference, risk, paper-trading, and wheel checks. Colab/Linux and installed-app acceptance remain pending.
- [ ] **T087:** Polish all frontend pages and responsive layouts.
  - Allocation: Implement packaging and operations locally. Build compatible static assets and run release integration in Colab; check ARM64 packaging in short CI and targeted Mac acceptance. Production runs on the Mac.
  - Progress: Added a reduced-motion override for in-page scrolling and constrained portfolio metric columns and text wrapping on narrow screens to prevent their three-column summary from overflowing. Visual/browser verification remains pending.
- [ ] **T088:** Complete backend, frontend, and browser regression tests in Colab.
  - Allocation: Implement packaging and operations locally. Build compatible static assets and run release integration in Colab; check ARM64 packaging in short CI and targeted Mac acceptance. Production runs on the Mac.
  - Progress: The Colab notebook separates the full Python/Ruff suite, frontend typecheck, static build validation, and a Linux browser smoke using temporary application data and synthetic demo bars. Execution is pending the read-only repository Secret and fresh runtime sync.
- [ ] **T089:** Validate release contents and macOS runtime dependency compatibility.
  - Allocation: Implement packaging and operations locally. Build compatible static assets and run release integration in Colab; check ARM64 packaging in short CI and targeted Mac acceptance. Production runs on the Mac.
- Progress: Added a static-export validator that rejects missing local HTML assets and references escaping the export directory; wired it into the Colab build, macOS installer, and ARM64 CI. Its three focused tests pass locally, and ARM64 workflow [run #53](https://github.com/brendonwang/QuantLab/actions/runs/38157826176) passed the export, staged-install, and Mac compatibility checks. Actual Colab build and packaged ARM64 dependency closure remain pending.
- [ ] **T090:** Execute the full production acceptance walkthrough on the Mac when access is available; otherwise provide precise verification instructions and retain the unverified status.
  - Allocation: Implement packaging and operations locally. Build compatible static assets and run release integration in Colab; check ARM64 packaging in short CI and targeted Mac acceptance. Production runs on the Mac.
  - Progress: Targeted local macOS ARM64 installer acceptance now passes with isolated app/data directories, static serving, SQLite persistence across restart, and clean shutdown. Full production acceptance remains pending until the Colab-built frontend and end-to-end product flows are available.
- [ ] **T091:** Resolve blocking defects and produce final reports.
  - Allocation: Implement packaging and operations locally. Build compatible static assets and run release integration in Colab; check ARM64 packaging in short CI and targeted Mac acceptance. Production runs on the Mac.
- [ ] **T092:** Deliver the complete documented release with installation, training, inference, and operating instructions.
  - Allocation: Implement packaging and operations locally. Build compatible static assets and run release integration in Colab; check ARM64 packaging in short CI and targeted Mac acceptance. Production runs on the Mac.
  - Progress: README covers macOS packaging/install, service control, backup/restore, data rights, model import, and forecast-only local inference; it assigns test/build/browser workflows to Colab and limits local source checks to lint and diff validation. `colab/README.md` documents training. Final instructions still need validation against a Colab-built frontend and complete packaged acceptance.

**Gate I:** A finished release can be installed and operated locally on the user's Mac without running development tooling or relying on an external production server.
  - Verification allocation: Implement packaging and operations locally. Build compatible static assets and run release integration in Colab; check ARM64 packaging in short CI and targeted Mac acceptance. Production runs on the Mac.

---
