# QuantLab implementation handoff

## Current state

- The local Mac checkout contains the seeded 92-task implementation backlog and decisions for the corrected local-development / Colab-compute / Mac-production model.
- The private GitHub repository `brendonwang/QuantLab` exists. The checkout is initialized locally but has not been pushed; the configured GitHub CLI credential is invalid.
- The FastAPI slice has SQLite-backed strategy create/read/update/archive operations, Alembic migrations, typed settings, persistent macOS data paths, and static frontend serving. API startup/status/shutdown and migrations passed a targeted local Mac acceptance check.
- `quantlab_core` contains the five-session executable-horizon label, validated instrument/universe/OHLCV contracts, and a deterministic fixture provider.
- The Next.js shell calls the health and strategy APIs through a typed client.
- The `scripts/quantlab` command starts, checks, and stops the local service. Local validation: 16 tests pass, Ruff passes, and the macOS ARM64 acceptance script passes on Apple Silicon. Colab/Linux and GitHub ARM64 CI have not run.

## Execution allocation

Edit source and do Git work locally. Run substantial model training/tuning, large backtests, preprocessing, expensive tests, Linux integration/browser checks, and compatible frontend builds in Colab. Sync source and persistent artifacts through the private repository and external artifact storage. Use short manually dispatched macOS ARM64 CI and targeted local acceptance checks. The released app must run entirely on the Mac without Colab.

## Next work

1. Restore GitHub shell access, commit and push the local source to the private repository, then run the setup notebook in a fresh Colab runtime.
2. Implement DuckDB/Parquet storage, ingestion, data quality, and provider provenance.
3. Build deterministic backtesting, ledger, cost, benchmark, and financial-invariant logic in `quantlab_core` before adding model or broker behavior.
4. Verify the static frontend/API workflow in Colab and run the frontend typecheck there.
5. Keep Colab, macOS ARM64 CI, and local Mac results distinct; do not dispatch Actions until included usage is known.

## Current blockers

- GitHub shell authentication is invalid, so the private repository cannot yet serve as the Colab source mirror.
- The Colab notebook has not been run; no Linux integration, training, large backtest, or compatible build has been verified.
- The macOS ARM64 workflow is manual and undispatched because included Actions usage has not been checked.
- The product remains an early scaffold; all remaining unchecked items in `TASKS.md` are still required.
