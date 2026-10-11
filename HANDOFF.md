# QuantLab implementation handoff

## Current state

- The local Mac checkout contains the seeded 92-task implementation backlog and decisions for the corrected local-development / Colab-compute / Mac-production model.
- The private GitHub repository `brendonwang/QuantLab` is configured as `origin`; `main` sync uses SSH. The GitHub CLI credential is invalid, but it is not needed for the Git sync.
- The FastAPI slice has SQLite-backed strategy create/read/update/archive operations, Alembic migrations, typed settings, persistent macOS data paths, and static frontend serving. API startup/status/shutdown and migrations passed a targeted local Mac acceptance check.
- `quantlab_core` contains the five-session executable-horizon label, validated instrument/universe/OHLCV contracts, a deterministic fixture provider, point-in-time features, the D-010 momentum forecast baseline, D-011 capped equal-weight target allocation, D-012 weekly rebalance events, D-013 simulated opening fills, D-014/D-015 immutable portfolio and corporate-action ledgers, and D-016 transaction-cost estimates.
- The Next.js shell calls the health and strategy APIs through a typed client.
- The `scripts/quantlab` command starts, checks, and stops the local service. Focused T028–T031 tests pass on this native Apple Silicon Mac (19 passed); T032 event/allocation/calendar checks pass (16 passed); T033 simulated-order tests pass (5 passed). Ruff and the lockfile check pass. `scripts/verify_macos_arm64.py` passed again after T039/T040, covering shared-core behavior, SQLite, DuckDB/Parquet, API startup, strategy persistence, and shutdown. The full suite was not rerun in this turn. Colab/Linux verification remains pending.
- macOS ARM64 workflow run #29 on `18744fc` passed in 33 seconds; run #28 on `95936c7` also passed. Colab remains pending because its notebook Secrets panel has no `QUANTLAB_GITHUB_TOKEN`.
- T008 has a deterministic shared-core synthetic OHLCV generator and unit coverage; Colab fixture parity is pending.
- T022 has a local DuckDB/Parquet implementation and small unit coverage. Keep it unchecked until the allocated Colab Linux/integration verification passes.
- T021 has a local Tiingo EOD adapter and mock-only coverage. Its free-tier request limits and personal/internal-use license are documented; keep it unchecked until Linux/Colab execution is verified.
- T023 has a local idempotent suffix ingestor with provider-row validation and unit coverage; keep it unchecked until Colab/Linux integration verification passes.
- T024 has explicit expected-session checks for missing, duplicate, and unexpected bars.
- T028 has shared-core XNYS session, membership, and strict neighboring-session helpers; the focused calendar tests pass on macOS ARM64. Colab/Linux verification remains pending.
- T029 has shared-core causal features for momentum, reversal, volatility, ATR, moving-average distance, relative and dollar volume, market-relative strength, SPY regime, and historically eligible average percentile ranks. Focused tests cover future invariance, incomplete-history rank exclusion, formula values, and stable empty output. Colab/Linux verification remains pending.
- T030 has the deterministic five-session asset, SPY, and separately named excess-return momentum baseline from the last 20-session geometric run rate. The forecast does not construct holdings or claim calibration. Colab/Linux verification remains pending.
- T031 has a shared-core equal-weight allocator with the 20% per-ETF default cap, explicit residual cash, deterministic symbol normalization, and duplicate rejection. Colab/Linux verification remains pending.
- T032 has shared-core weekly rebalance events using strict absolute-return thresholding, next-XNYS-session execution, capped equal-weight targets, explicit cash events, and XNYS prediction-session validation. Focused tests pass on macOS ARM64; Colab/Linux verification remains pending.
- T033 has stateless simulated market orders with stable IDs and deterministic next-session fills at raw opens, capped at 1% of reported daily volume by default. Daily opening liquidity is approximate; fees, spread, and slippage are deferred to T036. Focused tests pass on macOS ARM64; Colab/Linux verification remains pending.
- T034 has an immutable long-only ledger with fractional positions, fee-aware fills, order replay protection, cash-change journal entries, and raw-price equity. Seven focused tests and Ruff pass on macOS ARM64; Colab/Linux verification remains pending.
- T035 applies raw-bar splits before ex-date dividends, records zero-position actions, prevents replay/conflicting data, and enforces chronological actions-before-fills. Eleven focused tests and Ruff pass on macOS ARM64; Colab/Linux verification remains pending.
- D-015 fixes corporate-action order and replay semantics: apply splits and ex-date dividends to raw bars before opening fills; fractional shares remain; ex-date cash availability approximates payment timing because the bar contract lacks a payment date.
- D-016 defines transparent commission/slippage bps on filled raw notional; callers must select rates explicitly, and T039 records them in backtest provenance.
- D-017 fixes causal backtest ordering: size at signal-session raw close, apply next-session actions before open fills, sell before buy, proportionally clip buys to available cash after costs, and mark at raw close; required missing bars fail closed.
- D-018 fixes SPY alignment and performance formulas: adjusted-close-only SPY total return on exact snapshot sessions, simple close-to-close returns, 252-session annualization, zero-risk-free Sharpe, sample volatility, and peak-based drawdown; undefined short-sample metrics stay explicit.
- T037 implements the event-driven shared-core backtest: close-sized next-open target orders, execution-day split adjustment, actions-before-fills, sells-first volume-limited fills, proportional fee-aware buy scaling, raw-close snapshots, and fail-closed missing data. Six focused tests and Ruff pass on macOS ARM64; Colab/Linux verification remains pending.
- T038 aligns adjusted-close-only SPY equity to exact strategy snapshots and reports D-018 return, annualization, sample volatility, zero-risk Sharpe, and drawdown metrics. Focused tests and Ruff pass on macOS ARM64; Colab/Linux verification remains pending.
- T039 provides atomic canonical JSON persistence with a manifest-derived run ID, result and metrics, provenance labels derived from validated input bars, validated T037 fill IDs, and input-bar fingerprint verification; licensed raw bars are not stored. Focused tests and Ruff pass on macOS ARM64; Colab/Linux verification remains pending.
- T040 adds a deterministic end-to-end financial invariant for the 50% SPY target, 10 bps commission, 20 bps slippage, 2-for-1 split, $0.50 dividend, raw-close equity identity, nonnegative cash/positions, and reversed bar/event input order. The focused local test passes; Colab/Linux verification remains pending.
- T041 adds mobile Overview/Strategies navigation with shared hash-synced active state, `aria-current`, and keyboard focus styling. Colab build/browser verification remains pending; local browser launch was blocked because frontend dependencies are not cached and npm registry access is unavailable in this environment.
- T042 adds portfolio metric and research-activity panels with explicit empty states and a working link to strategy creation. Only the strategy count is backed by current persisted API data; backtest, training, active-strategy, paper-trading, trade, and alert endpoints are not implemented yet. Keep T042 unchecked until the relevant data flow and Colab browser verification are complete.
- T036 estimates separate commission and slippage from actual filled raw notional; callers pass the total to the ledger fee. Four focused cost tests and Ruff pass on macOS ARM64; Colab/Linux verification remains pending.
- T025 locally preserves raw and adjusted OHLCV plus dividend/split action fields, migrates the older DuckDB/Parquet schema, and refreshes adjusted history after a new tail action. Colab verification remains pending.
- T027 locally exposes read-only historical retrieval and an explicit Tiingo ingestion route backed by `quantlab_core`; endpoint tests use a mocked provider and never make network calls.
- T048 now has a bounded newest-first backtest history endpoint, completed-result retrieval, and JSON download. Results stay unavailable while a job is queued/running/failed. Focused API tests and Ruff pass locally; browser integration remains pending.
- T055 now has deterministic shared-core Ridge/LightGBM candidate search over explicit training and validation partitions, capped at 16 candidates and ranked by validation MSE. Nine focused model-search/LightGBM tests and Ruff pass locally; no holdout or profitability claim is made, and Colab parity remains pending.
- T047 now has a Backtesting workspace with saved strategy/version inputs, job polling and errors, performance metrics, hoverable portfolio/SPY and drawdown charts, fill history, and JSON export. Local API tests and static diff checks pass; frontend typecheck and browser flows remain pending.
- T056 now has five expanding chronological validation folds with overlapping-label purges and a final 15% holdout that the splitter does not return. Focused split tests and Ruff pass locally; no model evaluations have been run on these folds.

## Execution allocation

Edit source and do Git work locally. Run substantial model training/tuning, large backtests, preprocessing, expensive tests, Linux integration/browser checks, and compatible frontend builds in Colab. Sync source and persistent artifacts through the private repository and external artifact storage. Use short manually dispatched macOS ARM64 CI and targeted local acceptance checks. The released app must run entirely on the Mac without Colab.

## Next work

1. Add a fine-grained, repository-read-only GitHub token to Colab Secrets as `QUANTLAB_GITHUB_TOKEN`.
2. Run the setup notebook in a fresh Colab runtime and record Linux results separately.
3. Run the frontend typecheck and verify T047/T048 in the Colab browser; keep T049 unchecked until the full strategy-to-backtest workflow passes.
4. Continue the remaining model registry, optimization, inference, paper-trading, release, and documentation tasks from `TASKS.md`; preserve all 92 task IDs and leave platform/Colab gates unchecked until their allocated checks pass.
5. Keep Colab, macOS ARM64 CI, and local Mac results distinct; check included usage before each manual Actions dispatch.

## Current blockers

- The Colab bootstrap cell is repaired and saved. I checked the open notebook in Chrome; its Secrets panel says no secrets are saved, so a `QUANTLAB_GITHUB_TOKEN` entry is still required before private-repository sync and Linux verification can run.
- The Colab notebook has not been run; no Linux integration, training, large backtest, or compatible build has been verified.
- The macOS ARM64 workflow sets its isolated data directory through `$GITHUB_ENV`, avoiding the unsupported job-level `runner.temp` expression. Runs #28 and #29 passed; check included Actions usage before each future manual dispatch.
- The product remains an early scaffold; all remaining unchecked items in `TASKS.md` are still required.
