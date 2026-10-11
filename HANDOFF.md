# QuantLab implementation handoff

## Current state

- The local Mac checkout contains the seeded 92-task implementation backlog and decisions for the corrected local-development / Colab-compute / Mac-production model.
- The private GitHub repository `brendonwang/QuantLab` is configured as `origin`; both foundation commits are pushed on `main` over SSH. The GitHub CLI credential is invalid, but it is not needed for the Git sync.
- The FastAPI slice has SQLite-backed strategy create/read/update/archive operations, Alembic migrations, typed settings, persistent macOS data paths, and static frontend serving. API startup/status/shutdown and migrations passed a targeted local Mac acceptance check.
- `quantlab_core` contains the five-session executable-horizon label, validated instrument/universe/OHLCV contracts, and a deterministic fixture provider.
- The Next.js shell calls the health and strategy APIs through a typed client.
- The `scripts/quantlab` command starts, checks, and stops the local service. The current suite has 42 passing tests; Ruff, formatting, and lockfile checks pass locally. `scripts/verify_macos_arm64.py` passed on this Mac, covering shared-core behavior, SQLite, DuckDB/Parquet, API startup, strategy persistence, and shutdown. Colab/Linux and GitHub ARM64 CI have not run.
- T008 has a deterministic shared-core synthetic OHLCV generator and unit coverage; Colab fixture parity is pending.
- T022 has a local DuckDB/Parquet implementation and small unit coverage. Keep it unchecked until the allocated Colab Linux/integration verification passes.
- T021 has a local Tiingo EOD adapter and mock-only coverage. Its free-tier request limits and personal/internal-use license are documented; keep it unchecked until Linux/Colab execution is verified.
- T023 has a local idempotent suffix ingestor with provider-row validation and unit coverage; keep it unchecked until Colab/Linux integration verification passes.
- T024 has explicit expected-session checks for missing, duplicate, and unexpected bars; the exchange calendar remains a separate T028 dependency.
- T025 locally preserves raw and adjusted OHLCV plus dividend/split action fields, migrates the older DuckDB/Parquet schema, and refreshes adjusted history after a new tail action. Colab verification and portfolio-ledger accounting remain pending.
- T027 locally exposes read-only historical retrieval and an explicit Tiingo ingestion route backed by `quantlab_core`; endpoint tests use a mocked provider and never make network calls.

## Execution allocation

Edit source and do Git work locally. Run substantial model training/tuning, large backtests, preprocessing, expensive tests, Linux integration/browser checks, and compatible frontend builds in Colab. Sync source and persistent artifacts through the private repository and external artifact storage. Use short manually dispatched macOS ARM64 CI and targeted local acceptance checks. The released app must run entirely on the Mac without Colab.

## Next work

1. Commit and push the local source over SSH, then run the setup notebook in a fresh Colab runtime.
2. Add a fine-grained, repository-read-only GitHub token to Colab Secrets as `QUANTLAB_GITHUB_TOKEN`; record Linux results separately.
3. Verify T008 and T021–T027 in Colab; implement portfolio-ledger action accounting next.
4. Build deterministic backtesting, ledger, cost, benchmark, and financial-invariant logic in `quantlab_core` before adding model or broker behavior.
5. Verify the static frontend/API workflow in Colab and run the frontend typecheck there. Keep Colab, macOS ARM64 CI, and local Mac results distinct; do not dispatch Actions until included usage is known.

## Current blockers

- The Colab notebook has not been run; its Secrets panel currently needs a `QUANTLAB_GITHUB_TOKEN` entry for private-repository sync.
- The Colab notebook has not been run; no Linux integration, training, large backtest, or compatible build has been verified.
- The macOS ARM64 workflow is manual and undispatched because included Actions usage has not been checked.
- The product remains an early scaffold; all remaining unchecked items in `TASKS.md` are still required.
