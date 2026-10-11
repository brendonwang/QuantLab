# QuantLab decisions

## D-001 — Development and compute allocation

**Status:** Accepted
**Decision:** Source editing, refactoring, repository management, and ordinary lightweight inspection happen in the local Mac workspace. Google Colab is the execution environment for model training and tuning, large backtests, dataset preprocessing, expensive tests, Linux integration/browser tests, and compatible production builds. Use free Colab resources, persist source in the private `QuantLab` GitHub repository and artifacts outside temporary runtimes, and do not provision paid infrastructure. macOS ARM64 CI and targeted local acceptance checks cover Apple Silicon compatibility. Production runs entirely on the Mac without an active Colab session; Colab remains an optional retraining/export workflow.

**Reason:** This supersedes the original Colab-only development restriction while preserving Colab as the substantial-compute environment and keeping Mac production verification explicit.

## D-002 — Local production boundary

**Status:** Accepted
**Decision:** The finished single-user application runs on the Mac: static Next.js assets served by FastAPI, SQLite for application metadata, DuckDB and Parquet for analytical data, a local worker, model inference, backtesting, optimization, and simulated paper trading. Bind to `127.0.0.1`; do not require a hosted backend, database, frontend, or active Colab runtime. Persist user data under `~/Library/Application Support/QuantLab` on macOS.

## D-003 — Shared quantitative package

**Status:** Accepted
**Decision:** Put reusable feature, label, risk, portfolio, training, and inference logic in `packages/quantlab_core`. Both the local application and Colab workflows install and use that same package. Training artifacts must be portable, versioned, schema-checked, and accompanied by reference predictions; do not assume Linux-trained pickles or binaries load safely on macOS ARM64.

## D-004 — Trading clock and portfolio constraints

**Status:** Accepted
**Decision:** For signal session `t`, generate signals after its close, execute at the next eligible open `t+1`, and define the five-session open-to-open training label as `open[t+6] / open[t+1] - 1`. Use daily US-listed ETF OHLCV, a long-only unlevered portfolio, weekly rebalancing, SPY comparison, configurable transaction costs, and a configurable 20% default maximum ETF position. Use raw prices for execution and account for corporate actions without double-counting; adjusted OHLCV may support analysis but must not be combined with separate action cashflows in the same return. Prevent look-ahead and survivorship leakage.

**Reason:** Training, inference, backtesting, benchmark comparison, and paper trading must share one executable timing convention.

## D-005 — Safe execution modes

**Status:** Accepted
**Decision:** The default broker is a local simulated broker. Optional external execution is Alpaca paper trading only; live trading is out of scope. Order handling must be idempotent, constrained by risk checks, reconciled with broker state, and fail closed with an emergency stop.

## D-006 — Data and dependency boundaries

**Status:** Accepted
**Decision:** Use SQLite, Parquet, DuckDB, and local files for the initial single-user product. Preserve source provenance and license metadata; keep licensed market data local and do not publish or commit private datasets or credentials. Avoid paid cloud services and unnecessary infrastructure.

## D-007 — Verification policy

**Status:** Accepted
**Decision:** Report Colab Linux execution, GitHub macOS ARM64 CI, and local Mac acceptance separately. A Colab pass does not prove ARM64 compatibility. Keep the ARM64 workflow manual and short until included Actions usage is confirmed; never intentionally consume billable runner minutes.

## D-008 — Initial historical data provider

**Status:** Accepted
**Decision:** Use Tiingo's EOD daily API as the initial free historical-data adapter. Store its raw OHLCV values and attach provider and license provenance. The free Starter tier has limited symbol and request quotas, and its data is for personal/internal use only; keep it local, do not redistribute it, and recheck current plan terms before operational use.

**Reason:** It provides a token-authenticated historical daily endpoint suitable for a single-user local research application without adding a paid infrastructure requirement.
