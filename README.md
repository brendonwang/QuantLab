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

## Local lightweight checks

```sh
uv sync --all-packages
uv run pytest
uv run ruff check .
pnpm install
pnpm web:typecheck
```

Large backtests, model training/tuning, preprocessing, full browser integration, and production frontend builds belong in Colab. Run the manually dispatched macOS ARM64 workflow only within included Actions usage.

## Production target

For local development, run `scripts/quantlab start`, check with `scripts/quantlab status`, and stop with `scripts/quantlab stop`. The command serves static frontend files and the API at `http://127.0.0.1:8765`, with persistent Mac data under `~/Library/Application Support/QuantLab`.

On Apple Silicon, run `sh scripts/install-macos.sh` after syncing the Colab-built `apps/web/out` assets. It installs the app files under `~/Library/Application Support/QuantLab/app`, installs the locked Python dependencies, and adds `QuantLab.command` and `QuantLab Stop.command` to `~/Applications`. The installer requires `uv` to create the app's private Python environment; starting and stopping the installed app uses that environment directly. User data remains in the surrounding `QuantLab` directory.

## Offline backup and restore

Stop QuantLab before creating a backup. Backups include SQLite and its WAL/SHM sidecars, market data, models, datasets, experiment and backtest results, reports, exports, imports, and logs. Restore writes to a new directory and refuses to replace existing data.

```sh
scripts/quantlab stop
scripts/quantlab backup "$HOME/QuantLab-backup.zip"
scripts/quantlab restore "$HOME/QuantLab-backup.zip" "$HOME/Library/Application Support/QuantLab-restored"
QUANTLAB_DATA_DIR="$HOME/Library/Application Support/QuantLab-restored" scripts/quantlab start
```

Keep the archive outside the active `QUANTLAB_DATA_DIR`. Restore validates archive paths and SHA-256 checksums before publishing the restored directory.

## Historical market data

`quantlab_core.TiingoMarketDataProvider` retrieves raw daily OHLCV bars from Tiingo's EOD API using a token supplied by the caller. The free Starter tier currently allows 500 unique symbols per month, 50 requests per hour, and 1,000 per day. Tiingo licenses this data for personal/internal use; keep it local and do not redistribute it. Check [current pricing and limits](https://www.tiingo.com/pricing) and [API terms](https://www.tiingo.com/documentation/) before use, since provider plans and terms can change. QuantLab does not store the token in source or market-data files.

The adapter also preserves Tiingo's split- and dividend-adjusted OHLCV, `divCash`, and `splitFactor`; Tiingo assigns dividend cash to the ex-date. Use raw prices for execution and book corporate actions separately. Adjusted prices are available for analysis and must not be combined with those separate cashflows in the same return. Portfolio-ledger action accounting is still a later implementation task.

`GET /api/market-data/{symbol}?start=YYYY-MM-DD&end=YYYY-MM-DD` reads the local store. `POST /api/market-data/{symbol}/ingest?start=...&end=...` fetches and stores Tiingo history; set `TIINGO_API_TOKEN` in the local service environment to enable it. The API does not persist the token.
