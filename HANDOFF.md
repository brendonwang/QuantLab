# QuantLab implementation handoff

## Current state

- The local Mac checkout contains the seeded 92-task implementation backlog and decisions for the corrected local-development / Colab-compute / Mac-production model.
- The private GitHub repository `brendonwang/QuantLab` exists. The checkout is initialized locally but has not been pushed; the configured GitHub CLI credential is invalid.
- The FastAPI slice has SQLite-backed strategy create/read/update/archive operations, Alembic migrations, typed settings, persistent macOS data paths, and static frontend serving. API startup/status/shutdown and migrations passed a targeted local Mac acceptance check.
- `quantlab_core` contains the five-session executable-horizon label, validated instrument/universe/OHLCV contracts, and a deterministic fixture provider.
- The Next.js shell calls the health and strategy APIs through a typed client.
- The `scripts/quantlab` command starts, checks, and stops the local service. The current suite has 20 passing tests and Ruff checks pass locally. The macOS ARM64 acceptance script covers SQLite, DuckDB/Parquet, API startup, persistence, and shutdown. Colab/Linux and GitHub ARM64 CI have not run.
- T022 has a local DuckDB/Parquet implementation and small unit coverage. Keep it unchecked until the allocated Colab Linux/integration verification passes.

## Execution allocation

Edit source and do Git work locally. Run substantial model training/tuning, large backtests, preprocessing, expensive tests, Linux integration/browser checks, and compatible frontend builds in Colab. Sync source and persistent artifacts through the private repository and external artifact storage. Use short manually dispatched macOS ARM64 CI and targeted local acceptance checks. The released app must run entirely on the Mac without Colab.

## Next work

1. Restore GitHub shell access, commit and push the local source to the private repository, then run the setup notebook in a fresh Colab runtime.
2. Resolve GitHub sync credentials, push the local work, and run the corrected notebook in a fresh Colab runtime; record Linux results separately.
3. Continue market-data ingestion, quality checks, corporate actions, licensing provenance, and retrieval APIs.
4. Build deterministic backtesting, ledger, cost, benchmark, and financial-invariant logic in `quantlab_core` before adding model or broker behavior.
5. Verify the static frontend/API workflow in Colab and run the frontend typecheck there. Keep Colab, macOS ARM64 CI, and local Mac results distinct; do not dispatch Actions until included usage is known.

## Current blockers

- GitHub shell authentication is invalid, so the private repository cannot yet serve as the Colab source mirror.
- The Colab notebook has not been run; no Linux integration, training, large backtest, or compatible build has been verified.
- The macOS ARM64 workflow is manual and undispatched because included Actions usage has not been checked.
- The product remains an early scaffold; all remaining unchecked items in `TASKS.md` are still required.
