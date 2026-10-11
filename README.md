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

## Historical market data

`quantlab_core.TiingoMarketDataProvider` retrieves raw daily OHLCV bars from Tiingo's EOD API using a token supplied by the caller. The free Starter tier currently allows 500 unique symbols per month, 50 requests per hour, and 1,000 per day. Tiingo licenses this data for personal/internal use; keep it local and do not redistribute it. Check [current pricing and limits](https://www.tiingo.com/pricing) and [API terms](https://www.tiingo.com/documentation/) before use, since provider plans and terms can change. QuantLab does not store the token in source or market-data files.
