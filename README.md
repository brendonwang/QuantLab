# QuantLab

QuantLab is a local-first quantitative research and paper-trading application. Source is developed in this Mac workspace; Google Colab handles substantial compute and Linux integration runs. The completed production application will run locally without Colab.

## Current development entrypoints

- Python workspace and lint configuration: `pyproject.toml` (`uv`)
- Next.js static frontend: `apps/web` (`pnpm`)
- FastAPI and SQLite API: `apps/api`
- Shared local and Colab quantitative code: `packages/quantlab_core`
- Colab setup and workload guidance: `colab/`
- Implementation backlog: `TASKS.md`
- Accepted constraints: `DECISIONS.md`

## Local source checks

```sh
git diff --check
uv run ruff check .
```

Run the Python test suite, frontend typecheck/build, browser regression, Linux integration, large backtests, model training/tuning, and preprocessing in Colab. Use the manually dispatched macOS ARM64 workflow for platform checks only within included Actions usage; keep local Mac acceptance targeted to production startup, persistence, browser launch, and shutdown.

## Production target

For local development, run `scripts/quantlab start`, check with `scripts/quantlab status`, and stop with `scripts/quantlab stop`. The command serves static frontend files and the API at `http://127.0.0.1:8765`, with persistent Mac data under `~/Library/Application Support/QuantLab`.

On Apple Silicon, install Homebrew `libomp` first with `brew install libomp`; the installer checks for it and exits with this guidance if it is missing. Package the committed source with the Colab-built static export using `python3 scripts/package_macos.py /path/to/apps/web/out`. The export must include a `quantlab-source-revision.txt` marker matching the committed source SHA; the packager rejects stale frontend assets. The reproducible ARM64 archive includes the pinned uv 0.11.14 bootstrap and records its Git commit and export hash. Extract it, then run `sh QuantLab/scripts/install-macos.sh`; the installer uses bundled uv to create the locked private Python environment, downloading the Mac runtime and dependencies if needed. For direct source-checkout installs, it falls back to system uv. The installed launcher runs from the app's `.venv` without uv or Colab. App files live under `~/Library/Application Support/QuantLab/app`; user data remains in the surrounding `QuantLab` directory.

## Alpaca paper snapshot

Settings can save the Tiingo token and Alpaca paper API key/secret to the macOS Keychain. Environment variables (`TIINGO_API_TOKEN`, `ALPACA_PAPER_API_KEY`, and `ALPACA_PAPER_SECRET_KEY`) override saved values and remain the supported path for development, CI, and Colab. Credential values are never returned to the browser or written to QuantLab application data/logs. Keychain writes are available only on macOS; other platforms use environment variables. Tiingo persistent ingestion still separately requires `TIINGO_PERSISTENT_STORAGE_AUTHORIZED=1` for an eligible plan.

The Paper Trading page can display a point-in-time Alpaca paper account snapshot. The snapshot reads account, positions, and order history; paper order routes remain subject to the existing risk and execution rules. Local simulated trading remains separate.

The API accepts browser requests only from the production origin `http://127.0.0.1:8765`. For local Next.js development, set `QUANTLAB_DEV_FRONTEND_ORIGIN` to the exact loopback origin (for example `http://localhost:3000`) before starting the API. Non-loopback development origins are rejected.

## Offline backup and restore

Stop QuantLab before creating a backup. Backups include SQLite and its WAL/SHM sidecars, market data, models, datasets, experiment and backtest results, reports, exports, imports, and logs. Restore writes to a new directory and refuses to replace existing data.

```sh
scripts/quantlab stop
scripts/quantlab backup "$HOME/QuantLab-backup.zip"
scripts/quantlab restore "$HOME/QuantLab-backup.zip" "$HOME/Library/Application Support/QuantLab-restored"
QUANTLAB_DATA_DIR="$HOME/Library/Application Support/QuantLab-restored" scripts/quantlab start
```

Keep the archive outside the active `QUANTLAB_DATA_DIR`. Create the restore destination's parent directory first; restore validates archive paths and SHA-256 checksums, and refuses to replace an existing destination.

## Reset managed local data

Stop QuantLab, then run `scripts/quantlab reset-data` from the checkout or use the command shown in Settings for an installed copy. The command previews the managed file count and size and proceeds only after you type `DELETE QUANTLAB DATA`. It removes the SQLite database and all managed data areas, including local paper accounts, orders, fills, market data, models, datasets, backtests, reports, imports, exports, and logs. The app installation, configuration and lock files, macOS Keychain credentials, unmanaged files, and backup archives outside `QUANTLAB_DATA_DIR` remain. This cannot be undone through QuantLab; create an offline backup first if you may need the data again. Colab/Drive artifacts and external backup archives are separate copies and must be removed separately when provider terms require it.

## Historical market data

`quantlab_core.TiingoMarketDataProvider` retrieves daily OHLCV bars from Tiingo's EOD API using a token supplied by the caller. Tiingo's current [Terms of Use](https://app.tiingo.com/tos/) prohibit Starter and trial users from persistently storing both Tiingo data and derived products. QuantLab therefore blocks its persistent ingestion route by default. Set `TIINGO_PERSISTENT_STORAGE_AUTHORIZED=1` only when the active provider plan explicitly permits local retention; this setting is an operator attestation, not a plan check. Remove retained data if the plan expires, is canceled, or is downgraded where required by its terms. QuantLab does not store the token in source or market-data files.

The adapter also preserves Tiingo's split- and dividend-adjusted OHLCV, `divCash`, and `splitFactor`; Tiingo assigns dividend cash to the ex-date. Use raw prices for execution and book corporate actions separately. The local ledger applies splits then ex-date dividends before that session's fills, so a new same-day purchase receives no dividend. Adjusted prices are available for analysis and must not be combined with separate cashflows in a return. Because the current data contract has no payment date, the ledger credits dividends on the ex-date as an explicit timing approximation.

## Backtest metric conventions

Backtest artifacts keep the `annualized_return` field for compatibility; the UI labels it CAGR and annualizes over 252 observed XNYS intervals. Volatility, Sharpe, Sortino, tracking error, and information ratio use daily returns, a zero risk-free rate/target, and sample standard deviation where applicable. Sortino downside deviation uses all observed intervals and is unavailable without downside observations. Turnover is cumulative filled buy-plus-sell notional divided by mean daily equity; exposure is average invested equity. Net P/L is ending minus starting equity, while win rate uses profitable nonzero sell fills matched FIFO, including fees and pro-rata held dividends. Benchmark-relative return is strategy total return minus SPY total return. Insufficient or zero-denominator statistics are stored as null. See [D-046](DECISIONS.md#d-046--backtest-performance-metric-conventions) for the full formulas.

Colab training consumes an immutable `bars.parquet` snapshot and a point-in-time `eligibility.parquet` file through `quantlab_core.run_training_job`; it does not fetch market data or need provider credentials. A v2 checksummed manifest records the provider, active plan, eligibility source, and dated human attestations for source-data retention, derived-model storage, and cloud processing. Training fails closed unless all three are affirmative. These attestations do not verify provider terms, plan eligibility, or permissions. The runner rejects holdout observations and incomplete labels, validates Parquet types, and emits a portable model bundle plus result metadata containing the manifest and input-file hashes. Keep the small manifest beside the model and result for provenance checks. Keep T021 incomplete until a source and plan with compatible persistence rights are explicitly chosen.

To prepare a run, first obtain and validate the two Parquet snapshots from a source whose terms permit the intended local retention and Colab processing; QuantLab does not currently fetch or convert them, and no verified free historical source has been selected. The Research / Models panel currently accepts only a Tiingo v2 dataset manifest. Select it and click **Download selected manifest for Colab** to save canonical `dataset-manifest.json`; enter the training dates/settings and download `training-job.json`. The notebook link opens the notebook only: upload both JSON files in its training cell and upload the two Parquet files separately to the runtime Files pane. No upload or job execution is automatic. Treat imported results and comparison reports as unverified diagnostics.

For the training workflow and dataset preparation, see [`colab/README.md`](colab/README.md). In Research / Models, import the exported `model.qmodel` bundle, then register and activate it explicitly. Bundle checksums validate file integrity, not who trained the model or whether its data rights are valid. Use **Forecast with a registered model** for local inference, or call `POST /api/models/{artifact_id}/predict` with an XNYS `as_of` date, the point-in-time `eligible_symbols`, and an `eligibility_source` label. Replace the URL placeholder below with the 64-character `artifact_id` returned by import.

In Strategies, optionally pin a registered five-session return model by its exact artifact SHA; the momentum baseline remains the default. Backtests reload that artifact by SHA, verify its target and feature schema, and reject a start date before the bundle's declared holdout start. The selected model supplies absolute-return forecasts and the momentum baseline supplies expected SPY returns. Artifacts record the model and registry version with provenance marked unverified. This selection is explicit and does not follow the active model or place broker orders.

```sh
curl --fail --silent --show-error \
  -H 'Content-Type: application/json' \
  --data '{"as_of":"2025-01-03","eligible_symbols":["AAPL","MSFT"],"eligibility_source":"example-universe-v1"}' \
  'http://127.0.0.1:8765/api/models/<64-character-artifact-id>/predict'
```

Inference requires complete local point-in-time bars for the requested symbols and the model's market symbol. The response contains five-session forecasts only; it does not create orders. Data freshness, eligibility provenance, and model provenance are explicitly reported as unverified.

`GET /api/market-data/{symbol}?start=YYYY-MM-DD&end=YYYY-MM-DD` reads the local store. `POST /api/market-data/{symbol}/ingest?start=...&end=...` queues a durable ingestion job and returns HTTP 202; poll `GET /api/market-data/ingestions/{id}` for its status. Execution requires both `TIINGO_API_TOKEN` and `TIINGO_PERSISTENT_STORAGE_AUTHORIZED=1`; the API does not persist the token. The free historical-source choice remains open until a provider with terms compatible with local persistent storage is verified.
