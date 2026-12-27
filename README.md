# QuantLab

QuantLab is a local-first quantitative research and paper-trading application. Production runs locally on the Mac: a Next.js static frontend served by FastAPI, SQLite for application state, and DuckDB/Parquet for local market data; inference, backtests, and paper trading also run locally. Free Google Colab is optional development and training compute, not the production host. Source is developed in this Mac workspace.

## Reproducible model benchmark

QuantLab trained and exported a Ridge model in free Colab, then scored five-session open-to-open return forecasts against a momentum baseline. The frozen synthetic holdout spans 33 trading sessions from May 9 through June 26, 2023, with 66 paired forecasts.

| Forecaster | Mean absolute error (percentage points) | Mean squared error (decimal returns squared) |
| --- | ---: | ---: |
| Ridge | 0.577 | 0.000044577 |
| Momentum | 0.459 | 0.000044069 |

Momentum had lower errors on this fixture. This exploratory check demonstrates reproducible training and evaluation on generated data. It provides no evidence of market performance or profitability.

[Read the scorecard](artifacts/colab/verification/frozen-ridge-3b8fe5ad45bec8d4c79a9891d9dda51975a4405b/holdout-report.json) · [Download the model and reproducible inputs](artifacts/colab/verification/frozen-ridge-3b8fe5ad45bec8d4c79a9891d9dda51975a4405b/quantlab-holdout-3b8fe5ad45bec8d4c79a9891d9dda51975a4405b-20261226T203341Z-cd3bfdf9.zip) · [Inspect the tested source](https://github.com/brendonwang/QuantLab/commit/3b8fe5ad45bec8d4c79a9891d9dda51975a4405b) · [Run the benchmark](colab/README.md#run-from-the-command-line)

The [Colab training run](artifacts/colab/verification/cli-fe7da58002b170485415686afe9c7670f0b436b8/) used the same generated inputs. The [Mac package](artifacts/macos/verification/cli-fe7da58002b170485415686afe9c7670f0b436b8/) loaded the exported model and reproduced its reference forecast exactly after restart. A separate [14-year synthetic backtest](artifacts/colab/verification/cli-b6da96053c5f0267b2eb02df9ae4d2a1e5b99c51/) processed 144,402 daily bars across 41 symbols and checked 469 portfolio optimizations.

## Current development entrypoints

- Python workspace and lint configuration: `pyproject.toml` (`uv`)
- Next.js static frontend: `apps/web` (`pnpm`)
- FastAPI and SQLite API: `apps/api`
- Shared local and Colab quantitative code: `packages/quantlab_core`
- [Colab CLI setup, benchmark, and verification](colab/README.md#run-from-the-command-line)
- Implementation backlog: `TASKS.md`
- Accepted constraints: `DECISIONS.md`

## Change-based verification and release gates

Classify changed paths against the exact full base and source SHAs. For documentation-only changes, run only `git diff --check <full-base-sha>...<full-source-sha>` locally; no Colab sync is needed. For frontend changes, run typecheck, static build/export validation, and a targeted browser check for each affected UI section. For backend or `quantlab_core` changes, run focused tests for the changed code plus a focused API integration test or targeted browser flow for the affected boundary. Mixed changes use the union of their tiers. Use Colab for these checks and substantial compute; retain short macOS ARM64 CI and targeted local Mac acceptance for compatibility checks. See [`DECISIONS.md`](DECISIONS.md) and [`colab/README.md`](colab/README.md) for the full policy.

Before release acceptance, separately pass serial `pytest --durations=20` with its duration report reviewed, Ruff, the full browser smoke, the deterministic synthetic historical backtest, setup in a separate clean free Colab runtime, and macOS ARM64 acceptance. Record each check against its exact Git SHA and the notebook executable-cell digest. Use `scripts/run_colab_checks.py` to select committed cells and retrieve verified ZIPs through the Google Colab CLI. The runner saves the executed notebook and archives under `.quantlab-tools/colab/<sha>/`. Skipped or interrupted checks remain pending. Reuse compatible dependencies and Chromium on an active runtime, but do not interrupt a pinned run. Use free Colab resources only and stop before any billable CI runner usage. Clean-runtime setup passed at source SHA `3034a6bb9dc2f7856f6e08999a4ca4dae8b41d07` in Colab run `20261103T055538Z-2264b10c`; that result does not satisfy the setup gate for another source SHA.

## Install and operate on macOS ARM64

The release workflow uses Colab to build the static frontend, then packages and runs the application on Apple Silicon. The Colab-built export must contain `quantlab-source-revision.txt` matching the committed source SHA. The CLI `handoff` stage retrieves one ZIP containing the static ZIP and its JSON integrity receipt. Extract both files outside the source checkout on the Mac and retain them through package acceptance. Committing those artifacts before packaging changes `HEAD` and makes the export revision stale. Keep the source checkout on the same commit. The Mac packager validates the export and refuses a dirty tracked checkout, stale assets, non-ARM64 macOS, or a uv version other than 0.11.14.

The supplied entrypoints are `scripts/install-mac.sh`, `scripts/start-mac.sh`, `scripts/stop-mac.sh`, and `scripts/QuantLab.command` (installed as `~/Applications/QuantLab.command`). Run the installer first; the start, stop, and `.command` entrypoints use the installed application. Reload any open QuantLab browser tab after installing an update.

On Apple Silicon, install Homebrew `libomp` with `brew install libomp`. Local development requires uv 0.11.x; packaging requires exactly 0.11.14 as an ARM64 macOS executable. The packager checks its version and architecture and bundles that binary. From the repository root, install the pinned executable into an ignored, project-local directory so it does not replace another `uv` installation:

```sh
mkdir -p .quantlab-tools/uv-0.11.14
curl -LsSf https://astral.sh/uv/0.11.14/install.sh -o .quantlab-tools/install-uv-0.11.14.sh && \
  env UV_INSTALL_DIR="$PWD/.quantlab-tools/uv-0.11.14" UV_NO_MODIFY_PATH=1 \
  sh .quantlab-tools/install-uv-0.11.14.sh
export PATH="$PWD/.quantlab-tools/uv-0.11.14:$PATH"
uv --version
```

Add the same project-local directory to `PATH` in each development or packaging terminal.

From the clean source checkout run:

```sh
python3 scripts/package_macos.py /path/to/apps/web/out
```

By default, the command writes `dist/QuantLab-macos-arm64-<commit>.tar.gz`, where `<commit>` is the first 12 characters of the full source SHA. Copy and extract that archive on the Mac, then install it:

```sh
tar -xzf dist/QuantLab-macos-arm64-<commit>.tar.gz
sh QuantLab/scripts/install-macos.sh
```

The installer requires `rsync` on `PATH`, creates the locked private Python environment, and installs launchers in `~/Applications`. Launch `~/Applications/QuantLab.command`. For CLI control, run the installed app's launcher from any directory:

```sh
"$HOME/Library/Application Support/QuantLab/app/scripts/quantlab" status
"$HOME/Library/Application Support/QuantLab/app/scripts/quantlab" stop
"$HOME/Library/Application Support/QuantLab/app/scripts/quantlab" start
```

The stop launcher is also available at `~/Applications/QuantLab Stop.command`. The app serves the static frontend and FastAPI at `http://127.0.0.1:8765` and stores user data under `~/Library/Application Support/QuantLab`; `quantlab.db` holds application state, and `market-data/market.duckdb` plus `market-data/market.parquet` hold the local market-data catalog and snapshot. App files are under the `app` subdirectory. The installed app uses its own environment and does not need uv or an active Colab session after installation. The package install may need network access once to fetch the Mac Python runtime and dependencies.

Stopping waits for an active backtest or market-data ingestion to finish before releasing the local worker and its storage lock. The stop command waits up to 10 seconds; if it reports that the service did not stop, check `"$HOME/Library/Application Support/QuantLab/app/scripts/quantlab" status`. While the owned process is draining, status reports `running (unhealthy or shutting down)` and exits nonzero. `unknown` means PID ownership cannot be verified or a healthy listener has no matching PID; do not treat it as stopped. Wait until status reports `stopped` before operating on the data. Queued jobs remain persisted and are processed after the next start.

For staged Mac release checks, use the export produced from the same committed source revision. Download the ZIP and matching JSON receipt directly from Colab (or from Drive if you explicitly opted in), then verify and stage them together:

The release verifier uses port `8765` by default and exits without starting or stopping any process if that port is occupied. Set `QUANTLAB_TEST_PORT` to a free port before the command if needed.

```sh
export_dir="/tmp/quantlab-static-export-<source-sha>"
python3 scripts/import_colab_static_export.py \
  "/path/to/quantlab-static-export-<run-id>.zip" \
  "$export_dir" \
  --receipt "/path/to/quantlab-static-export-<run-id>.json"
QUANTLAB_REQUIRE_STATIC_EXPORT=1 \
  QUANTLAB_STATIC_EXPORT="$export_dir" \
  QUANTLAB_MODEL_BUNDLE="/path/to/model.qmodel" \
  QUANTLAB_TRAINING_RESULT="/path/to/training-result.json" \
  QUANTLAB_DATASET_MANIFEST="/path/to/dataset-manifest.json" \
  sh scripts/verify_macos_release.sh
```

Receipt import checks the archive filename and SHA-256, the source revision marker, extracted file count, and the deterministic content digest before staging. Those values establish file consistency; they do not independently attest that Colab performed the build. The package step still requires the export revision to match the current committed source. The staged startup, static-serving, and persistence checks do not replace the separate full browser walkthrough.

### Try the portable synthetic Ridge demo

Install and start the macOS ARM64 package built from [source SHA `dba2c6adb6216a20cf6732250faf44caaded2546`](https://github.com/brendonwang/QuantLab/commit/dba2c6adb6216a20cf6732250faf44caaded2546) using the workflow above. In **Market Data**, use symbol `QLSMOKE` and dates `2019-10-01` through `2024-03-08`, then click **Create synthetic demo**. This creates generated bars for an offline demonstration.

In **Research / Models**, choose the tracked [Ridge smoke ZIP](artifacts/colab/verification/cli-dba2c6adb6216a20cf6732250faf44caaded2546/20261227T222732Z-86e594fc/quantlab-ridge-smoke-dba2c6adb6216a20cf6732250faf44caaded2546-2dfd525db1a6.zip) under **SYNTHETIC COLAB MODEL SMOKE ZIP**. After its integrity and source checks pass, click **Register this artifact**, then **Activate explicitly**. Under **Forecast with a registered model**, select the registered Ridge model, use signal date `2024-01-05`, symbol `QLSMOKE` and eligibility source `synthetic browser smoke`, and click **Run local forecast**. This runs inference locally without placing orders.

The matching [packaged Mac browser record](artifacts/macos/verification/cli-dba2c6adb6216a20cf6732250faf44caaded2546/receipt.json) records synthetic-only model registration and restart persistence for this source SHA. The demo tests portability and does not measure market performance.

### Manual production acceptance walkthrough

Run this only after installing a package built from the current commit with its matching Colab export. The walkthrough is local and uses synthetic bars; it does not establish market performance or verify a licensed data source.

Before the walkthrough, build the static export from the exact app source SHA being packaged, and run the Colab CLI `ridge registered` stages at that same SHA. The Mac verifier accepts source-bound Ridge and LightGBM bundles only when metadata and training-job model types match, the source revision is a full lowercase SHA, and the training job declares provider `synthetic`. For packaged release checks, the app package, static export, and model bundle must share one source SHA; the training result and dataset manifest must match that bundle. Check that `synthetic_only` is `true`, `performance_claim` is `false`, and the recorded model hash matches `model.qmodel`. The full-mode verifier imports and activates the model, registers the manifest, imports the result through the API, restarts the API, checks result persistence, and repeats inference. To run the checkout-based check, use the clean source checkout at that same SHA with `uv run --package quantlab-api python scripts/verify_macos_model_portability.py --mode full --model-bundle /path/to/model.qmodel --training-result /path/to/training-result.json --dataset-manifest /path/to/dataset-manifest.json --source-sha "$(git rev-parse HEAD)"`. The record stays synthetic-only and unverified: matching hashes do not prove Colab execution, input contents, provider rights, or performance. Provider-backed result imports remain blocked pending the D-067/D-069 rights reviews. The production release command above uses the installed package and isolated Mac data directory to seed synthetic bars before startup, import/register/activate the bundle, register its matching synthetic manifest, and import the matching training result through the packaged API. It records the exact unverified result response in the receipt, verifies that record after restarting the app, repeats forecast-only inference against the shared core, and confirms zero orders. The full Research / Models browser interaction remains a separate acceptance step.

1. Start the installed app, check its status, and open the local site:

   ```sh
   APP="$HOME/Library/Application Support/QuantLab/app/scripts/quantlab"
   "$APP" start
   "$APP" status
   open http://127.0.0.1:8765
   ```

   Confirm the Overview loads and the service indicator reports connected.

2. In **Market Data**, enter a demo-only symbol and a range containing multiple XNYS sessions, then choose **Create synthetic demo**. Confirm bars load, the page labels them synthetic/test, stored-symbol search finds the symbol, and the quality report is visible. This must not call a licensed provider.

3. Open **Strategies** and confirm the generated baseline strategy is listed. Open **Backtesting**, confirm the strategy and date range are preselected, submit the backtest, and wait for a completed status. Inspect the equity/drawdown charts and fills, then export the result JSON. If you compare runs, use only completed runs with matching data and execution assumptions.

4. In **Research / Models**, import a source-bound synthetic Ridge bundle produced at the same full source SHA as the packaged app, confirm integrity validation while provenance remains unverified, register it, and explicitly activate it. Run forecast-only inference for the demo symbol using an XNYS signal session covered by the generated bars. Confirm a finite prediction, no orders or portfolio targets, and the synthetic/unverified labels. The historical T061/T049 browser workflow used a bundle trained at SHA `1e355441ee2f9c2c32a79dcd1dc3709234bcccbf`; keep that evidence tied to its recorded app/model revisions, since that bundle cannot pass the current-source packaged release check.

   For the historical T049 workflow, create a mean-variance strategy using its matching T061 Ridge model, run a synthetic backtest strictly after the bundle's `2023-06-26` holdout end, and verify the saved model/version/optimizer settings, risk and accounting diagnostics, and result export. Open **Portfolio** and confirm its values correspond to this completed run with the displayed run-period and unit labels. Restart the app and browser; confirm the model and backtest remain persisted, then repeat the same inference and confirm the prediction is unchanged. This is workflow evidence only and makes no performance claim; it does not replace the same-SHA packaged release gate.

5. Open **Paper Trading**, create a local simulated account with sufficient cash, and submit one small order for the demo symbol. Choose a signal session whose next eligible XNYS session is no later than the most recently completed XNYS session; for a demo ending today, choose a signal session at least two XNYS sessions before today. Process due orders and confirm the fill and position appear. Restart the app with `"$APP" stop` then `"$APP" start`; verify the backtest and simulated account still appear. Alpaca checks are separate and must use paper credentials only.

6. Open **Settings**, confirm the app version, data path, available storage, and bounded diagnostics. Finish with `"$APP" stop` and confirm `"$APP" status` reports stopped.

Record the package source SHA, export content SHA, model archive SHA, model bundle SHA, app status, before/after forecast, no-order result, and any failed step. Keep T090 open until this walkthrough passes against the current-revision Colab export and matching synthetic Ridge bundle; a fixture-based release smoke or Linux browser run alone is not packaged Mac acceptance.

Source synchronization uses [anonymous read-only access to the public repository](colab/README.md#public-source-sync-and-exposed-token). Keep GitHub credentials out of notebook cells, output, logs, and chat.

## Alpaca paper snapshot

Settings can optionally save a Tiingo API token and Alpaca paper API key/secret to the macOS Keychain. Environment variables (`TIINGO_API_TOKEN`, `ALPACA_PAPER_API_KEY`, and `ALPACA_PAPER_SECRET_KEY`) override saved values and remain the supported path for development, CI, and Colab. The saved Alpaca account keys also authenticate Alpaca market-data requests; values are never returned to the browser or written to QuantLab application data/logs. Keychain writes are available only on macOS; other platforms use environment variables. Tiingo ingestion separately requires a structured `TIINGO_RIGHTS_REVIEW_JSON` operator attestation. Alpaca ingestion requires `ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON`; both reviews are attestations and do not establish legal clearance.

The installed Settings page reports these reviews but does not edit them. The local service reads the review from its start environment. Only use a review that reflects an independent check of the applicable provider terms and plan; API access alone is not evidence of these rights. Keep the JSON file outside the source checkout. To start with an already reviewed Alpaca v2 file, use Terminal on every start or restart:

```sh
APP="$HOME/Library/Application Support/QuantLab/app/scripts/quantlab"
REVIEW="$HOME/Library/Application Support/QuantLab/alpaca-market-data-rights-v2.json"

"$APP" stop
ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON="$(cat "$REVIEW")" "$APP" start
```

Use the same pattern with `TIINGO_RIGHTS_REVIEW_JSON` for Tiingo. The selected review must remain available to the service when it processes queued ingestion; if no reviewed environment is supplied after restart, provider ingestion stays fail-closed. The Finder `.command` launcher does not inherit a review exported in a Terminal window.

The Paper Trading page can display a point-in-time Alpaca paper account snapshot. The snapshot reads account, positions, and order history; paper order routes remain subject to the existing risk and execution rules. Local simulated trading remains separate.

The API accepts browser requests only from the production origin `http://127.0.0.1:8765`. For local Next.js development, run the API and frontend in separate terminals from the repository root after installing workspace dependencies (`uv sync --all-packages` and `pnpm --dir apps/web install --frozen-lockfile`). Keep the API's allowed origin and the frontend's API URL aligned:

```sh
# Terminal 1: FastAPI at http://127.0.0.1:8765
QUANTLAB_DATA_DIR="$HOME/Library/Application Support/QuantLab Development" QUANTLAB_DEV_FRONTEND_ORIGIN=http://127.0.0.1:3000 uv run --package quantlab-api uvicorn app.main:app --host 127.0.0.1 --port 8765

# Terminal 2: Next.js at http://127.0.0.1:3000
NEXT_PUBLIC_API_URL=http://127.0.0.1:8765 pnpm --dir apps/web dev --hostname 127.0.0.1 --port 3000
```

`NEXT_PUBLIC_API_URL` is required because the development frontend has no API proxy and otherwise sends requests to Next.js itself. `QUANTLAB_DEV_FRONTEND_ORIGIN` must match the browser page's exact origin (`http://127.0.0.1:3000` in this example); non-loopback development origins are rejected.

## Offline backup and restore

Stop QuantLab before creating a backup. For the installed app, use its bundled CLI. Backups include SQLite and its WAL/SHM sidecars, market data, models, datasets, experiment and backtest results, reports, exports, imports, and logs. Restore writes to a new directory and refuses to replace existing data.

```sh
APP="$HOME/Library/Application Support/QuantLab/app/scripts/quantlab"
"$APP" stop
"$APP" backup "$HOME/QuantLab-backup.zip"
"$APP" restore "$HOME/QuantLab-backup.zip" "$HOME/Library/Application Support/QuantLab-restored"
QUANTLAB_DATA_DIR="$HOME/Library/Application Support/QuantLab-restored" "$APP" start
```

Keep the archive outside the active `QUANTLAB_DATA_DIR`. Create the restore destination's parent directory first; restore validates archive paths and SHA-256 checksums, and refuses to replace an existing destination.

Restore supports ZIP Stored and Deflate members. It accepts at most 100,000 archive members including the manifest, a 128 MiB central directory, and a 32 MiB manifest. Restored file data is limited to 100 GiB total uncompressed size.

## Reset managed local data

Stop QuantLab, then run `scripts/quantlab reset-data` from the checkout or use the command shown in Settings for an installed copy. The command previews the managed file count and size and proceeds only after you type `DELETE QUANTLAB DATA`. It removes the SQLite database and all managed data areas, including local paper accounts, orders, fills, market data, models, datasets, backtests, reports, imports, exports, and logs. The app installation, configuration and lock files, macOS Keychain credentials, unmanaged files, and backup archives outside `QUANTLAB_DATA_DIR` remain. This cannot be undone through QuantLab; create an offline backup first if you may need the data again. Colab/Drive artifacts and external backup archives are separate copies and must be removed separately when provider terms require it.

## Historical market data

Alpaca is the default for new Market Data panel and API requests. Tiingo remains an optional adapter that clients can select explicitly. `quantlab_core.TiingoMarketDataProvider` retrieves daily OHLCV bars from Tiingo's EOD API using a token supplied by the caller. The FastAPI persistent ingestion route is blocked by default. Configure `TIINGO_RIGHTS_REVIEW_JSON` as a v2 review object containing exactly `provider` (`Tiingo`), `plan_tier`, `terms_url` (HTTPS Tiingo domain), `reviewed_on` (`YYYY-MM-DD`), `rights_review_version: 2`, and the six required boolean fields `personal_research_allowed`, `local_retention_allowed`, `local_visualization_allowed`, `derived_artifacts_allowed`, `cloud_processing_allowed`, and `redistribution_allowed`; reject missing, extra, or wrongly typed fields. Training manifests carry the version marker and six booleans directly in `license_review`, using `source_retention_allowed` for the local/source-retention dimension; provider ingestion review JSON names that same dimension `local_retention_allowed`. Each boolean gates only its matching use: local ingestion requires `local_retention_allowed: true`, derived-artifact writes require `derived_artifacts_allowed: true`, and Colab/cloud processing requires `cloud_processing_allowed: true`; personal research, local visualization, and redistribution each require their corresponding flag. Existing v1 reviews remain unchanged and incomplete; rights absent from v1 are unknown and cannot satisfy a gate, and v1 records are not rewritten as v2. The exact review is recorded on each durable ingestion job and returned in job status. The worker requires that same valid review to remain configured when the job starts; update or remove the review to stop queued work. These fields are an operator attestation, not a terms or plan check and not legal clearance. Direct calls to the low-level shared-core `ingest_daily()` helper and `ParquetMarketDataStore.put()` do not enforce source-retention rights, so their callers must review rights before persisting raw bars. The v2 contract also requires the shared-core backtest artifact sink to reject derived-artifact writes unless every applicable review explicitly allows them. Remove retained data if the plan expires, is canceled, or is downgraded where required by its terms. QuantLab does not store the token in source or market-data files.

Account/feed entitlement and rights for personal research, local/source retention, local visualization, derived-artifact storage, Colab/cloud processing, and redistribution remain unverified. API clients that omit `provider` use Alpaca; clients can select Tiingo explicitly. Configure `ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON` as a v2 JSON object containing exactly `provider` (`Alpaca`), `plan_tier`, `feed` (`iex`, `otc`, `sip`, or `boats`), `terms_url` (HTTPS Alpaca domain), `reviewed_on`, `rights_review_version: 2`, and the six required boolean fields `personal_research_allowed`, `local_retention_allowed`, `local_visualization_allowed`, `derived_artifacts_allowed`, `cloud_processing_allowed`, and `redistribution_allowed`; reject missing, extra, or wrongly typed fields. Existing v1 reviews remain unchanged and incomplete; rights absent from v1 are unknown, cannot satisfy a gate, and are not rewritten as v2. Only `local_retention_allowed: true` enables local market-data ingestion; derived-artifact writes, Colab/cloud processing, personal research, local visualization, and redistribution each require their corresponding boolean to be explicitly true. The queued job pins the selected feed and review, and the worker stops if either changes before fetching. The review is an unverified operator attestation, does not check the user's plan, and does not prove rights. The Alpaca adapter fetches matching raw and `adjustment=all` bars for the same feed and date range, preserving raw OHLCV for execution and storing adjusted OHLCV/volume for gated training inputs. It maps explicit-USD `cash_dividends`, USD `capital_gains_distributions`, and forward/reverse splits into the existing ex-date ledger fields. Capital-gains distributions sum the supplied long- and short-term rates as gross per-share cash and preserve the source event type; this is a portfolio cash-flow mapping, not investor tax treatment. The adapter fails closed for unsupported in-range or undatable events, unit splits, and missing, empty, or non-USD cash-distribution currency. It retrieves a broad process-date interval and filters actions locally by ex/effective date because the API filters on `process_date`, but its `complete` REST snapshot can omit incomplete actions, may be delayed, and has no update/delete tombstones. Full-range refresh is best-effort reconciliation, not a completeness guarantee. Adjusted inputs do not establish a complete corporate-action ledger. Keep T021 open until the data rights and required corporate-action coverage meet product requirements. See Alpaca's [Market Data API authentication and plan documentation](https://docs.alpaca.markets/us/docs/about-market-data-api), [Corporate Actions REST reference](https://docs.alpaca.markets/us/reference/corporateactions-1), and [Market Data OpenAPI specification](https://docs.alpaca.markets/us/openapi/market-data-api.json).

For quantitative use, every Alpaca bar is labeled `snapshot`, including when REST reports `data_quality=complete`; delayed events mean that status is not an end-to-end completeness guarantee. Legacy or unattested feeds default to `unknown`; use `verified` only with explicit completeness evidence or attestation. Action-sensitive raw-price features, raw-volume calculations exposed to split risk, covariance from raw inputs, and ledger/backtest calculations must fail closed unless the required action coverage is verified. Fully adjusted inputs may support calculations that do not rely on the corporate-action ledger. See [D-066](DECISIONS.md#d-066--fail-closed-on-unverified-corporate-action-completeness); T021 remains open for provider rights and completeness review.

The adapter also preserves Tiingo's split- and dividend-adjusted OHLCV, `divCash`, and `splitFactor`; Tiingo assigns dividend cash to the ex-date. Use raw prices for execution and book corporate actions separately. The local ledger applies splits then ex-date dividends before that session's fills, so a new same-day purchase receives no dividend. Adjusted prices are available for analysis and must not be combined with separate cashflows in a return. Because the current data contract has no payment date, the ledger credits dividends on the ex-date as an explicit timing approximation.

## Backtest metric conventions

Backtest artifacts keep the `annualized_return` field for compatibility; the UI labels it CAGR and annualizes over 252 observed XNYS intervals. Volatility, Sharpe, Sortino, tracking error, and information ratio use daily returns, a zero risk-free rate/target, and sample standard deviation where applicable. Sortino downside deviation uses all observed intervals and is unavailable without downside observations. Turnover is cumulative filled buy-plus-sell notional divided by mean daily equity; exposure is average invested equity. Net P/L is ending minus starting equity, while win rate uses profitable nonzero sell fills matched FIFO, including fees and pro-rata held dividends. Benchmark-relative return is strategy total return minus SPY total return. Insufficient or zero-denominator statistics are stored as null. See [D-046](DECISIONS.md#d-046--backtest-performance-metric-conventions) for the full formulas.

Colab training consumes an immutable `bars.parquet` snapshot and a point-in-time `eligibility.parquet` file through `quantlab_core.run_training_job`; it does not fetch market data or need provider credentials. A v2 checksummed manifest records the provider, active plan, eligibility source, and dated human attestations for personal research, source-data retention, derived-model storage, and cloud processing. Provider-backed training fails closed unless all four are affirmative. These attestations do not verify provider terms, plan eligibility, or permissions. The runner rejects holdout observations and incomplete labels, validates Parquet types, and emits a portable model bundle plus result metadata containing the manifest and input-file hashes. The notebook then creates a deterministic `quantlab-training-output-<source-sha>-<job-id>.zip` and a `SHA256SUMS.json` receipt. It contains `model.qmodel`, `training-result.json`, `model-comparison.json`, `dataset-manifest.json`, `training-job.json`, and `source-revision.txt`; synthetic runs additionally include the hash-verified `dataset/bars.parquet` and `dataset/eligibility.parquet`, while provider runs omit raw input files and retain only their manifest hashes. The training cell automatically prompts the browser to download the ZIP; compare its printed archive SHA-256, then extract it outside the source checkout. Use the contained model, result, manifest, and job files for local registration/import; treat `model-comparison.json` as an unverified diagnostic. Preserve the archive and derived outputs only when the reviewed rights permit it. Matching hashes and source revision establish consistency, not authorship or provider permissions. Keep T021 incomplete until a source and plan with compatible persistence rights are explicitly chosen.

To prepare a run, first obtain and validate two Parquet snapshots from a source whose terms permit the intended local retention and Colab processing. The Research / Models panel accepts Alpaca v3 and Tiingo v2 dataset manifests; Tiingo is an optional alternate path. The Alpaca adapter provides raw and adjusted bars plus an action snapshot. Its `adjustment=all` bars can support the shared-core training basis after the active feed entitlement and required personal-research, source-retention, derived-artifact, and Colab-processing rights are independently reviewed. Their action status remains `snapshot`; it does not establish the completeness required for raw-price execution, the ledger, or other action-sensitive calculations. Use synthetic data meanwhile and keep T021 open until provider rights and the separate action-completeness requirements for raw-price use are satisfied. Select the matching manifest and click **Download selected manifest for Colab** to save canonical `dataset-manifest.json`; enter the training dates/settings and download `training-job.json`. Put both JSON files and all manifest-listed Parquet files in one local folder. Use the [Colab CLI training command](colab/README.md#reproducible-model-training) to validate and upload them. No upload or job execution is automatic. Treat imported results and comparison reports as unverified diagnostics.

For the provider-backed training workflow and dataset preparation, see [`colab/README.md`](colab/README.md). For a no-provider end-to-end Ridge training/export/import/inference run using generated data only, see its [Synthetic Ridge portability smoke](colab/README.md#synthetic-ridge-portability-smoke) section. In Research / Models, download `training-job.json` using the same `dataset-manifest.json` you used for training; this registers the manifest in that local QuantLab database. After the Colab training cell, download the source-bound training-output ZIP and its printed SHA-256 handoff, extract it outside the source checkout, and keep the archive until import checks are complete. Use the contained `model.qmodel`, `training-result.json`, `dataset-manifest.json`, and `training-job.json`; provider ZIPs intentionally do not contain the raw Parquet inputs. Keep the same local data directory/database between job preparation and result import. Start QuantLab and open Research / Models. Import the `.qmodel` bundle, register the returned artifact, then optionally import the matching `training-result.json` for unverified diagnostics. Activate a model only as an explicit operator action. Bundle checksums validate file integrity, not who trained the model or whether its data rights are valid. Use **Forecast with a registered model** for local inference, or call `POST /api/models/{artifact_id}/predict` with an XNYS `as_of` date, the point-in-time `eligible_symbols`, and an `eligibility_source` label. Replace the URL placeholder below with the 64-character `artifact_id` returned by import.

In Strategies, optionally pin a registered five-session return model by its exact artifact SHA; the momentum baseline remains the default. Backtests reload that artifact by SHA, verify its target and feature schema, and reject a start date before the bundle's declared holdout start. The selected model supplies absolute-return forecasts and the momentum baseline supplies expected SPY returns. Artifacts record the model and registry version with provenance marked unverified. This selection is explicit and does not follow the active model or place broker orders.

```sh
curl --fail --silent --show-error \
  -H 'Content-Type: application/json' \
  --data '{"as_of":"2025-01-03","eligible_symbols":["AAPL","MSFT"],"eligibility_source":"example-universe-v1"}' \
  'http://127.0.0.1:8765/api/models/<64-character-artifact-id>/predict'
```

Inference requires complete local point-in-time bars for the requested symbols and the model's market symbol. The response contains five-session forecasts only; it does not create orders. Data freshness, eligibility provenance, and model provenance are explicitly reported as unverified.

`GET /api/market-data/{symbol}?start=YYYY-MM-DD&end=YYYY-MM-DD` reads the local store. `POST /api/market-data/{symbol}/ingest?start=...&end=...&provider=alpaca|tiingo` queues a durable ingestion job and returns HTTP 202; poll `GET /api/market-data/ingestions/{id}` for its status. New requests default to Alpaca; Tiingo is an optional provider that clients can select explicitly. The selected provider must have its credentials and current rights-review environment variable configured before the job is accepted. Provider-backed training remains gated; Alpaca returns raw OHLCV for execution alongside `adjustment=all` OHLCV fields for gated training inputs, and maps explicit-USD cash dividends, USD capital-gains distributions, and forward/reverse splits as described above. Do not combine adjusted prices with separate action cashflows; the corporate-action snapshot does not establish completeness.
