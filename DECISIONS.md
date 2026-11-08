# QuantLab decisions

## D-001 — Development and compute allocation

**Status:** Accepted
**Decision:** Source editing, refactoring, repository management, and ordinary lightweight inspection happen in the local Mac workspace. Google Colab is the execution environment for model training and tuning, large backtests, dataset preprocessing, expensive tests, Linux integration/browser tests, and compatible production builds. Use free Colab resources, using a GPU when it benefits the workload and CPU otherwise or when a GPU is unavailable. Persist source in the private `QuantLab` GitHub repository and artifacts outside temporary runtimes; do not provision paid infrastructure. macOS ARM64 CI and targeted local acceptance checks cover Apple Silicon compatibility. Production runs entirely on the Mac without an active Colab session; Colab remains an optional retraining/export workflow.

**Reason:** This supersedes the original Colab-only development restriction while preserving Colab as the substantial-compute environment and keeping Mac production verification explicit. It changes where code and compute run, not the original 92-task backlog or its quantitative, security, deployment, and product acceptance requirements; TASKS.md remains authoritative for their status.

## D-002 — Local production boundary

**Status:** Accepted
**Decision:** The finished single-user application runs on the Mac: static Next.js assets served by FastAPI, SQLite for application metadata, DuckDB and Parquet for analytical data, a local worker, model inference, backtesting, optimization, and simulated paper trading. One FastAPI process owns the local worker; a per-data-directory OS lock prevents concurrent instances from recovering or claiming each other's jobs. Bind to `127.0.0.1`; do not require a hosted backend, database, frontend, or active Colab runtime. Persist user data under `~/Library/Application Support/QuantLab` on macOS. At startup, reject a symlinked configured data root and symlinks at fixed managed-directory paths rather than creating or chmodding through those links.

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
**Decision:** Use SQLite, Parquet, DuckDB, and local files for the initial single-user product. Preserve source provenance and license metadata; keep licensed market data local and do not publish or commit private datasets or credentials. Install Homebrew `libomp` for LightGBM on macOS ARM64. Avoid paid cloud services and unnecessary infrastructure.

## D-007 — Verification policy

**Status:** Accepted
**Decision:** Report Colab Linux execution, GitHub macOS ARM64 CI, and local Mac acceptance separately. A Colab pass does not prove ARM64 compatibility. Keep the ARM64 workflow manual and short on the standard GitHub-hosted M1 runner (currently `macos-15` in this repository; use a documented standard equivalent if availability changes). For the private repository, confirm included Actions minutes cover the run before dispatch and stop before any billable runner use; see the [runner reference](https://docs.github.com/en/actions/reference/runners/github-hosted-runners) and [Actions limits](https://docs.github.com/en/actions/reference/limits).

**Change-tier rule:** For iteration, docs-only changes need the exact-range diff check; frontend changes need typecheck, static build/export validation, and a targeted browser check; backend or `quantlab_core` changes need focused tests and relevant integration checks. Reuse compatible dependencies and Chromium in an active free Colab runtime, but reserve a separate clean runtime for the release setup gate. These tiers do not replace the serial full Python profile with `pytest --durations=20`, Ruff, full browser smoke, deterministic synthetic backtest, clean-runtime setup, or ARM64 acceptance. Record each result against its full source SHA and mark skipped or unrecovered checks pending. Keep pytest serial until isolation is verified; do not use paid infrastructure without approval.

## D-008 — Initial historical data provider

**Status:** Accepted
**Decision:** Keep Tiingo's EOD daily API as an adapter for plans whose current terms permit the required local retention. Attach provider and license provenance, and do not redistribute its data. Personal/internal-use language does not itself grant durable storage rights: Tiingo Starter and trial data must not enter QuantLab's persistent store, as specified by D-040.

**Reason:** The adapter remains useful when an eligible plan is selected, while the local persistence requirement must follow the active plan's terms.

## D-009 — Point-in-time daily features

**Status:** Accepted
**Decision:** Emit features at the signal-session close using only data through that session. Define n-session momentum as adjusted close[t] / adjusted close[t-n] - 1 for n = 5, 20, and 60; short-term reversal as the negative one-session return; 20-session volatility as annualized sample standard deviation of daily returns; ATR as the 14-session simple average of true range divided by adjusted close, where true range uses adjusted high/low and prior adjusted close, with high minus low for a series' first observation; moving-average distance as adjusted close / 20-session simple moving average - 1; relative volume as current adjusted volume divided by the mean of the prior 20 sessions; dollar volume as raw close times raw volume; market-relative strength as the asset's 20-session momentum minus SPY's; and SPY regime features as its 20-session momentum, 60-session momentum, and distance from its 200-session simple moving average. Add session-local average percentile ranks for 5-, 20-, and 60-session momentum over eligible, feature-ready instruments. Require per-session historical eligibility input for cross-sectional ranks; never infer historical membership from today's surviving universe. Feature generation does not fit preprocessing statistics.

**Limit:** Tiingo adjusted fields are stored as current provider snapshots, not historical revision vintages. The feature code can enforce causal calculations over supplied rows, but it cannot reconstruct when a provider correction became available.

## D-010 — Momentum baseline forecast

**Status:** Accepted
**Decision:** The T030 baseline predicts the next five-session absolute return by extending the last 20-session adjusted-close geometric return at a constant daily rate: `(1 + momentum_20)^(5/20) - 1`. Also emit the matching SPY baseline forecast and the asset forecast minus that SPY forecast as a separately named expected excess return. Use the D-004 five-session open-to-open horizon; keep T030 to prediction output and leave selection, target weights, rebalance timing, and execution to later tasks.

**Reason:** This gives the simplest deterministic absolute-return baseline while keeping benchmark-relative predictions distinct for cash-aware portfolio construction. It is a transparent heuristic, not a calibrated or profitability claim.

## D-011 — Equal-weight allocation and cash

**Status:** Accepted
**Decision:** T031 accepts the already selected eligible symbols and assigns each the same target weight, capped at 20% of total portfolio equity by default. Do not redistribute weight removed by the cap; leave it as explicit cash. With no selected symbols, target 100% cash. Normalize and sort symbols for deterministic output, and reject duplicates after normalization. Signal selection and rebalance timing remain outside this allocator.

**Reason:** This satisfies the long-only, unlevered, cash-aware ETF baseline and avoids silently exceeding the configured concentration limit when fewer than five ETFs are selected.

## D-012 — Weekly rebalance signals

**Status:** Accepted
**Decision:** Generate rebalance signals after the close on the final XNYS session of each ISO calendar week, including shortened holiday weeks, and target execution at the next XNYS open. A symbol qualifies only when its predicted five-session absolute return is strictly greater than a configurable threshold, defaulting to 0%; do not use its excess-return forecast as the absolute-return gate. Apply T031 equal-weight targets and preserve cash. Emit an all-cash rebalance event when a scheduled session has no usable predictions.

**Reason:** This makes the D-004 weekly close-to-next-open schedule deterministic and keeps negative absolute-return forecasts in cash without conflating benchmark-relative return with absolute return.

## D-013 — Simulated market orders and opening fills

**Status:** Accepted
**Decision:** T033 uses stateless, deterministic simulated market orders with stable caller-supplied order IDs. An order submitted after signal session `t` is eligible only on the next XNYS session. Fill against the matching bar's raw open and cap filled quantity at 1% of reported daily volume by default; return any remainder as unfilled. Use fractional share quantities. Opening prices and daily-volume participation are approximations because daily bars do not show executable opening liquidity. Fills exclude fees, spreads, and slippage; T036 applies transaction costs. T034's ledger must apply each stable order ID no more than once.

**Reason:** This gives historical backtests and local simulation one reproducible execution rule, with an explicit liquidity limit and an idempotent ledger boundary.

## D-014 — Portfolio ledger and valuation

**Status:** Accepted
**Decision:** T034 represents ledger state as immutable cash, normalized long-only fractional share positions, and an ordered fill journal. Keep internal USD and share arithmetic as unrounded Python floats, and round only for display/export. Applying a fill deducts buy notional plus a finite nonnegative fee, or adds sell proceeds less fee; reject any buy that would make cash negative, any sell above the held quantity, or a fee on a zero-quantity fill. An exact replay of an order ID and fee is a no-op; reuse of that ID with different fill data or fee is an error. Record each applied fill and cash change. Compute equity as cash plus each held quantity times its finite positive raw mark price, requiring a mark for every open position. Corporate-action and transaction-cost handling follow D-015 and D-016, respectively.

**Reason:** This keeps backtest and paper-trading accounting auditable, long-only, unlevered, replay-safe, and consistent with the raw-price execution rule in D-004.

## D-015 — Ex-date split and dividend accounting

**Status:** Accepted
**Decision:** Apply non-neutral corporate actions from each symbol's raw EOD row on its XNYS ex-date, before that session's opening fills. Apply the split first by multiplying the shares carried from the prior close by `split_factor`; retain fractional shares and do not create cash-in-lieu. Then credit `post-split shares × dividend_cash` to cash. When one row contains both actions, the dividend is per post-split share. The following raw prices are already post-action; never apply the same action to adjusted prices or use adjusted prices for ledger valuation/execution. Use a stable symbol/session action ID and an immutable action journal; an exact replay is a no-op and changed data under the same ID is an error. Record effective actions even when the position is zero, so replay cannot grant a dividend to a later purchase. Neutral rows do nothing. Because the current EOD contract has no payment date, the ex-date cash credit is an explicit timing approximation and may make funds available before actual payment.

**Reason:** Tiingo documents `split_factor` as `splitTo / splitFrom`, `divCash` on the ex-date, and raw and adjusted prices where adjustments incorporate both splits and dividends. Using raw bars plus one journaled action path preserves the portfolio equity invariant without double counting. [Tiingo EOD documentation](https://www.tiingo.com/documentation/end-of-day), [split documentation](https://www.tiingo.com/documentation/corporate-actions/splits), [dividend documentation](https://www.tiingo.com/documentation/corporate-actions/dividends).

## D-016 — Deterministic transaction costs

**Status:** Accepted
**Decision:** Model commission and slippage as separate, explicit nonnegative basis-point rates applied to the actual filled notional at the raw fill price: `filled_quantity × raw_fill_price × rate_bps / 10,000`. Unfilled quantity incurs no cost. Return the two cost components and their total; pass the total to the T034 ledger as the fill fee so buys and sells reduce cash consistently. The cost-model object requires explicit rates; `(0, 0)` is an explicit zero-cost scenario, not an implicit default. Persist the selected rates with backtest provenance in T039. This deterministic model is an estimate and does not infer market impact from daily bars.

**Reason:** Separate inputs make the baseline assumptions visible and reproducible while preserving T033's raw-open reference price and T034's single fee-aware accounting path.

## D-017 — Causal historical backtest execution

**Status:** Accepted
**Decision:** At each rebalance signal close, compute target share quantities from that session's raw close marks and ledger equity; do not size orders from the next session's open. Keep the resulting order quantities fixed until execution, adjusting pending quantities by an execution-session split factor before fills. For each XNYS session, apply raw corporate actions before fills, execute sells before buys at matching raw opens under the D-013 daily-volume cap, apply D-016 costs through the T-034 ledger, then mark held positions at raw closes. Require exact signal, execution, and held-position marks; fail closed on missing required bars rather than carrying stale or adjusted prices. If an overnight gap makes buys unaffordable, scale that session's volume-capped buy fills proportionally to the available cash after sells and costs; leave the remainder unfilled. The cash clip changes only executable quantity and never recomputes the signal-close order target. Do not use adjusted prices in execution or ledger valuation.

**Reason:** This keeps signal generation causal and separates target sizing from execution-price effects, while preserving long-only, unlevered accounting when next-open prices gap beyond close-based targets.

## D-018 — Backtest benchmark and return metrics

**Status:** Accepted
**Decision:** Align SPY benchmark observations to the exact XNYS close sessions in the portfolio snapshots and require a positive adjusted close for every one. Compute SPY buy-and-hold total return from adjusted closes alone, normalized to the portfolio's equity at the first snapshot; do not apply separate SPY action cashflows to this adjusted-price series. For the portfolio and benchmark, use close-to-close simple returns, cumulative return `last_equity / first_equity - 1`, annualized return `(last_equity / first_equity) ** (252 / n) - 1` for `n` close-to-close periods, sample daily standard deviation times `sqrt(252)` for annualized volatility, and mean daily return divided by sample standard deviation times `sqrt(252)` for a zero-risk-free-rate Sharpe ratio. Maximum drawdown is the minimum equity-to-prior-running-peak ratio minus one, including the first snapshot. With one snapshot, total return and drawdown are zero and annualized metrics are undefined; volatility and Sharpe are undefined with fewer than two return observations or zero return variance. These annualized statistics are descriptive and assume uncorrelated daily returns.

**Reason:** Same-session total-return comparisons make strategy and SPY results directly comparable. Adjusted-close-only benchmark returns respect D-004's ban on mixing adjusted prices with separately applied actions; the explicit sample and annualization rules make short-window outputs reproducible. Standard square-root-of-time volatility scaling can be biased when returns are autocorrelated. [CFA Institute on portfolio performance evaluation](https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/portfolio-performance-evaluation), [William Sharpe on the Sharpe ratio](https://web.stanford.edu/~wfsharpe/art/sr/sr.htm), [CFA Institute on annualized daily volatility and autocorrelation](https://rpc.cfainstitute.org/research/cfa-digest/2013/11/autocorrelation-effects-on-cta-and-equity-risk-measurement-digest-summary).

## D-019 — Persisted backtest provenance

**Status:** Accepted
**Decision:** Store each completed run as a canonical JSON artifact under the local app's persistent `backtests` directory. Include a reproducibility manifest with the code revision, shared-core version, exact run parameters and rebalance events, input bar fingerprint, and provider/license provenance, alongside daily snapshots, fills, corporate actions, and T038 metrics. Compute the run ID as SHA-256 of the canonical manifest; exact repeated writes are idempotent and conflicting contents under an existing ID are errors. Write through a temporary file and atomic replacement so an interrupted save cannot leave a partial result. Keep licensed raw market data and credentials out of run artifacts; replay requires the local dataset to match the recorded fingerprint.

**Reason:** Content-addressed manifests make local runs comparable and auditable across Mac and Colab without relying on temporary runtime storage or copying licensed source data into experiment outputs.

## D-020 — Historical eligibility for backtest jobs

**Status:** Accepted
**Decision:** A backtest job must use explicit `eligible_symbols_by_session` data from the selected, versioned strategy configuration. Require membership for each XNYS session supplied to feature generation, including warm-up sessions; record the eligibility source with the immutable job snapshot. Never infer historical membership from currently stored symbols or today's universe. Reject missing membership, missing eligible-session bars, or required execution/held-position bars rather than filling gaps or silently changing the universe.

**Reason:** D-009 requires historical eligibility for cross-sectional ranks. Pinning the input to the selected strategy version makes asynchronous execution reproducible and prevents survivorship-biased universe reconstruction.

## D-021 — Walk-forward validation windows

**Status:** Accepted
**Decision:** Use five expanding training windows over the first 85% of the supplied XNYS signal sessions. Each validation block spans 10% of the safe development period; the final 15% is reserved as an untouched holdout and is not returned by the walk-forward splitter. Purge training dates until each retained label ends at least six XNYS sessions before the first validation date, matching the five-session forward label in D-004. Since that label ends at `t+6`, enforce this as a distance of at least 12 XNYS session indices from the training signal date to the validation start. Withhold any pre-holdout signal date fewer than seven XNYS sessions before the first holdout date so its forward label cannot use a holdout opening price. Fail when the input cannot provide nonempty purged folds and a holdout.

**Reason:** Expanding chronological folds provide repeated out-of-sample windows while keeping overlapping labels out of training and keeping final holdout rows away from model selection. Fold metrics remain research diagnostics and are not evidence of profitability by themselves.

## D-022 — Experiment history contains validation metadata only

**Status:** Accepted
**Decision:** Store each completed or failed model experiment as a bounded SQLite metadata record. Fix the target to the five-session absolute return and require chronological XNYS training and validation boundaries with at least six sessions between the final training label boundary and validation start. Require the record to reference a registered, content-addressed training job and require its target, seed, and four split dates to match that job. The job is linked to a registered immutable dataset manifest whose hash and provider are validated. Record model settings, at most 16 validation trials, selected validation MSE, seed, code revision, shared-core version, and an optional artifact checksum. Do not store holdout metrics, raw market bars, credentials, filesystem paths, or tracebacks in experiment records. Failed runs use a short failure-code enum and cannot claim a selected validation score. Treat run status, model/settings, validation scores, artifact checksums, and submitted dates as caller-reported metadata. Import may link an experiment to a content-addressed model bundle and check its result metadata and input-file hashes against the registered manifest, but hashes do not prove Colab execution, actual input-file contents, licensing, truthful row counts, or truthful metrics. API responses remain explicitly unverified.

**Reason:** Experiment history must support reproducibility and record negative runs without exposing secrets or letting model selection consume the untouched final holdout.

## D-023 — Portfolio optimization input horizon

**Status:** Accepted
**Decision:** Portfolio optimization accepts finite five-session simple-return forecasts and an unannualized covariance matrix for five-session simple returns. Both inputs must refer to the same XNYS signal session and the same normalized, sorted symbol universe. Forecasts may be negative but cannot be below -100%; covariance must be finite, symmetric, and positive semidefinite within scale-aware numerical tolerance. Use absolute-return forecasts for portfolio growth; excess returns remain a separate benchmark statistic. Estimate inputs using data available by the signal close only.

**Reason:** Matching forecast and risk horizons avoids mixing a five-session expected return with daily or annualized risk. Explicit dates and symbols prevent look-ahead and accidental alignment errors.

## D-024 — Regularized five-session covariance

**Status:** Accepted
**Decision:** Estimate risk from the latest 252 non-overlapping five-session open-to-open total returns available through the signal session. Use adjusted open prices and never add separate corporate-action cashflows to those returns. When adjusted opens are absent, permit raw opens only when every bar in the estimation window has neutral corporate-action fields; fail on mixed price bases or missing required bars. Center the aligned return observations and apply Oracle Approximating Shrinkage (OAS) toward a scaled-identity covariance target. Do not annualize the resulting five-session covariance.

**Reason:** Non-overlapping observations match the executable horizon while avoiding the duplicate information in overlapping five-session windows. OAS stabilizes covariance estimates without adding another runtime dependency. Adjusted prices capture total-return risk without double-counting action cashflows; raw-price fallback is safe only when no action needs adjustment.

## D-025 — Convex mean-variance targets

**Status:** Accepted
**Decision:** T064 maximizes `μᵀw − λwᵀΣw` using absolute five-session simple-return forecasts and unannualized five-session covariance from D-023/D-024. Require an explicit finite positive `λ`; it is an uncalibrated risk-aversion input, not an inferred user preference. Use a long-only, unlevered budget (`0 ≤ wᵢ ≤ max_weight`, `sum(w) ≤ 1`), with the default per-ETF cap of 20% from D-004 and residual allocation left in cash. Solve with CVXPY's Clarabel solver and accept only an exact optimal status; otherwise return no targets. Solver exceptions become a generic failure without a fallback portfolio; keep the original exception chained for diagnostics. Numerical PSD projection may remove only negative round-off already permitted by the covariance contract. T065 extends these baseline constraints with strategy-configured position, cash, liquidity, and concentration controls. The objective does not model cash yield, transaction costs, or market impact.

**Reason:** A matched five-session objective keeps return and risk units aligned. Long-only budget constraints preserve D-004, and explicit risk aversion avoids hiding a risk preference in a default. Clarabel is included with CVXPY and supports quadratic programs. [CVXPY solver documentation](https://www.cvxpy.org/tutorial/solvers/index.html)

## D-026 — Portfolio turnover, costs, and extended limits

**Status:** Accepted
**Decision:** T065 takes current signal-close portfolio weights for the complete optimization universe, all constraints aligned to the same XNYS signal session, and an explicit nonnegative turnover-penalty coefficient. Define turnover as gross absolute weight change `sum(abs(target - current))`, including buys and sells; estimate D-016 transaction costs by applying the explicit `TransactionCostModel` rates to that total. Do not silently substitute zero rates. Keep D-004's global 20% ETF cap unless callers supply explicit per-symbol limits (use 5% for individual stocks); never infer instrument type from ticker text. Permit a configurable minimum cash reserve, defaulting to 0%, while residual cash remains `1 - sum(weights)`. Optional liquidity limits use 20-session mean raw dollar volume (`close × volume`) known through the signal close and cap each symbol's absolute target-weight change at `participation_rate × ADV / signal-close equity`; default participation matches D-013's 1%. The next-open executor remains authoritative and caps fills using actual execution-session volume. Optional concentration limits use caller-supplied point-in-time underlying sector-exposure fractions that cover each instrument's full weight; fail closed on incomplete look-through data. Do not treat a broad-market ETF as a single stock sector or infer underlying holdings. Accept only finite, feasible weights under all configured constraints.

**Reason:** Summing absolute changes counts both the buy and sell fills that incur D-016 costs, while keeping the turnover penalty and cost estimate in portfolio-return units. Signal-session alignment, raw dollar-volume limits, and complete point-in-time look-through exposures preserve causal inputs and the distinction between ETF concentration and its underlying sector exposure.

## D-027 — Causal optimizer integration in historical backtests

**Status:** Accepted
**Decision:** Keep equal-weight allocation as the backward-compatible default. In mean-variance mode, invoke the allocator after that signal session's corporate actions and prior fills, derive held weights from the ledger and raw signal-close marks, and schedule the resulting targets for the next XNYS open. Optimize the current eligible universe above the configured absolute-return threshold plus any currently held symbols, using their same-session five-session forecasts; fail closed when a held symbol has no current forecast instead of inventing a return or silently dropping its turnover. Load at least seven calendar years of bars to support the 252-observation covariance estimator, while passing only bars dated on or before each signal session. Use the last 20 signal-date sessions for raw `close × volume` ADV. Apply transaction costs, participation, cash, per-symbol caps, and optional sector caps only with complete same-session input; sector exposures must be explicitly supplied as point-in-time data. Persist effective target events, optimizer settings, a strategy-config digest, and fingerprints covering both execution and covariance bars.

**Reason:** This keeps the target decision causal, aligns current holdings and risk inputs to one date and universe, and makes missing forecasts or historical data visible failures rather than implicit assumptions.

## D-028 — Imported model artifact validation

**Status:** Accepted
**Decision:** Accept model bundles as bounded binary uploads and validate them through the shared-core loader before persistence. Store validated bytes atomically under their SHA-256 content ID; verify the content ID and rerun bundle validation when loading. Expose model type, version, feature schema, target, and validation score only as metadata from the validated bundle. Mark artifact integrity as validated while keeping training and artifact provenance unverified; internal checksums and reference prediction parity do not authenticate the publisher. Keep versioned activation and selection in T073.

**Reason:** Content addressing prevents silent replacement and supports portable local inference, while explicit provenance status avoids treating self-reported training metadata as authenticated evidence.

## D-029 — Point-in-time local model inference

**Status:** Accepted
**Decision:** Local inference requires an explicit XNYS signal date and the caller's explicit eligible-symbol universe and source label. Read no bars after that date, use the latest 200 XNYS sessions for the feature warmup, and fail the whole request when any requested symbol lacks an exact-session bar or complete feature history. Apply the bundle's validated feature schema and market benchmark. Return only forecasts for the bundle's absolute next-open to open-after-five-session target; do not create orders or portfolio weights. Never substitute an older data session. Data freshness and the caller-supplied eligibility source remain unverified until a local authority records them.

**Reason:** Explicit date and universe inputs preserve point-in-time feature ranks and make missing data visible. Separating forecasts from orders keeps model outputs from bypassing the later paper-trading risk controls.

## D-030 — Versioned model registry and activation

**Status:** Accepted
**Decision:** Register only locally stored bundles that pass content-address and bundle validation. Assign an immutable, monotonically increasing registry version per prediction target; derive model type, bundle version, feature schema, and validation MSE from the validated bundle while keeping publisher provenance unverified. Activation is an explicit user action recorded in append-only history, with the current selection resolved per target. Never promote a model by validation score or silently change the explicit-artifact inference route. Registry writes use a process-local lock under D-002's single-process local application boundary; add database-level serialization before supporting multiple API workers.

Strategy backtests may pin a registered bundle by its exact SHA. Validate the registration, target, schema, and holdout start both when queuing and when executing the job; never resolve the selected model through the active-model pointer. Use its absolute-return forecasts for signal and optimizer inputs, retain the momentum baseline for expected SPY returns, and persist the selected SHA and registry metadata with provenance marked unverified.

**Reason:** Content-addressed artifacts and explicit activation make model selection reviewable and reversible without treating validation metadata as evidence of a financially superior model.

## D-031 — Paper-trading broker boundary

**Status:** Accepted
**Decision:** Keep the broker port and its normalized account, position, and order snapshots in the API application layer; brokerage credentials and network adapters do not belong in `quantlab_core`. A market-order request carries a stable client order ID, normalized symbol, side, fractional quantity, and XNYS signal session; its eligible session is the next XNYS session under D-004. Expose only `local_simulated` and `alpaca_paper` execution modes. Backtesting remains separate, and live trading has no mode or adapter. Snapshots identify their execution mode; any acknowledged Alpaca order requires its remote broker order ID, while a rejection before acknowledgment may omit it. The port supports account and position snapshots, order listing and lookup, order submission, and cancellation. Adapters return validated snapshots; risk checks, durable account/order state, idempotent submission, and reconciliation remain in T075 and T077–T079.

**Reason:** A small API-layer port lets the local simulator and Alpaca paper adapter share an order lifecycle without mixing broker state with quantitative logic or treating simulated fills as external broker executions.

## D-032 — Local simulated account funding and persistence

**Status:** Accepted
**Decision:** A local simulated account is created only with an explicit finite positive opening cash balance in USD. The API assigns an opaque persistent account ID and fixes its mode to `local_simulated`. New accounts start with no positions and equity equal to cash. Allow multiple accounts; provide create, list, and read operations, with no reset or delete route so account history is preserved. Store account records in the local SQLite database under D-002. Order execution, risk checks, fill accounting, and account reconciliation remain separate follow-up work.

**Reason:** Explicit opening capital and persistent local identity make simulated balances reviewable and reproducible without introducing brokerage credentials or confusing simulation with external paper execution.

## D-033 — Alpaca paper order timing and transport

**Status:** Accepted
**Decision:** Keep the Alpaca adapter in the API layer and hardcode the paper API origin. Submit only market-on-open (`opg`) orders after 19:00 ET on the signal session, which queues them for the following opening auction; reject fractional quantities because Alpaca does not support fractional OPG orders. Disable HTTP redirects, use a short timeout, and return sanitized transport errors. Never retry an ambiguous submission in the adapter; T077 must look up the stable client order ID before deciding whether a retry is safe. Keep credentials out of `quantlab_core`, persistent application records, and logs. The optional account/position/order snapshot makes only GET requests; it does not submit or cancel orders. Credential resolution and storage follow D-045. See the [Alpaca create-order reference](https://docs.alpaca.markets/us/v1.1/reference/postorder), [order-list reference](https://docs.alpaca.markets/us/v1.1/reference/getallorders-1), and [authentication guide](https://docs.alpaca.markets/us/v1.1/docs/authentication-1).

**Reason:** The paper-only origin, auction timing, and whole-share constraint keep broker execution aligned with D-004 while preventing credential leakage or unsafe duplicate submissions.

## D-034 — Durable idempotent broker submission

**Status:** Accepted
**Decision:** Before calling a broker, persist the exact normalized order request under the broker execution mode, broker account ID, and stable client order ID, protected by a unique database constraint and D-002's process-local lock. Require the account ID to be nonblank, unpadded, and at most 128 characters. Return the stored canonical snapshot for exact duplicates and reject a reused key with different request data. If submission raises or returns a mismatched snapshot, look up the client order ID before recovery. When lookup cannot confirm a matching order, persist an unknown outcome and fail closed; later attempts look up first and never blindly resubmit. Persist no credentials. This primitive is not an external order route and does not enable submission before T078 risk controls.

**Reason:** Durable intent plus broker lookup prevents local retries or restarts from duplicating an ambiguously acknowledged external order.

## D-035 — Paper-order pre-trade risk limits

**Status:** Accepted
**Decision:** Before a fresh broker submission, require risk context to match execution mode, broker account, and XNYS signal session; require positive equity, cash between zero and equity, and exact-session raw close bars for the proposed symbol, held target symbol, and every pending buy. Reject sells when the proposed quantity plus active pending sells exceeds the held long quantity. Reject buys when their estimated notional plus all active pending buy notionals exceeds available cash; pending sell proceeds do not increase available cash. For buys, reject when current target-symbol market value plus pending buy notional and proposed buy notional exceeds equity times the symbol maximum weight. Default the cap to 20%, following D-004's initial ETF universe; callers may configure a lower cap for other assets. Persist a fresh risk rejection as the canonical rejected order snapshot under its idempotency key without contacting the broker. Stable rejection codes are `missing_risk_context`, `risk_context_mismatch`, `invalid_signal_session`, `invalid_account_values`, `invalid_order`, `invalid_risk_context`, `missing_reference_bar`, `bar_session_mismatch`, `sell_exceeds_position`, `insufficient_cash`, and `symbol_exposure_limit`. These checks estimate market-on-open notional at the signal-session raw close; opening gaps and fees can still cause a broker to reject an approved paper order. They do not guarantee a fill.

**Reason:** Close-based estimates provide deterministic, point-in-time pre-trade checks using available account, position, and pending-order state while keeping the opening-price uncertainty explicit.

## D-036 — Broker reconciliation and emergency stop

**Status:** Accepted
**Decision:** Persist an emergency-stop latch per broker mode and account. Serialize stop, submission, reconciliation, and clearing through D-002's process-local order lock. A stop commits before best-effort cancellation of every accepted or partially filled remote order; cancellation failures are returned as stable sanitized codes and never clear the latch. Reconciliation validates broker account identity and remote snapshots against persisted intents, updates matching canonical snapshots, and activates the stop on duplicate remote IDs, risk-rejected orders appearing remotely, mismatches, untracked active remote orders, or unresolved/active local orders absent remotely. Never infer that an absent unknown order is safe. Clearing is explicit and allowed only after a complete audit shows no active remote or local orders, discrepancies, or unresolved intents. No automatic reset or public order route is added here.

**Reason:** Durable account-scoped stops and fail-closed reconciliation preserve order safety across restarts while keeping execution behind the existing broker boundary.

## D-037 — Market-data quality and snapshot fingerprint

**Status:** Accepted
**Decision:** The market-data quality report compares the currently stored rows in the requested inclusive date range with XNYS sessions for that range and reports missing, duplicate, and unexpected sessions. Its `snapshot_sha256` is the shared-core canonical SHA-256 of those stored bar records, including their provider/license and corporate-action fields; it is `null` when no rows are stored. This fingerprint identifies content only. It does not identify a provider revision, prove data freshness, or authenticate the data source.

**Reason:** A content fingerprint makes local snapshots comparable without implying a durable dataset registry or historical provider-vintage support.

## D-038 — Research and model registry presentation

**Status:** Accepted
**Decision:** Show experiment dates, status, validation scores, and artifact IDs as unverified client-reported metadata under D-022. Show model-bundle content integrity separately from publisher provenance under D-028. Keep registration and per-target activation explicit under D-030; never activate a model based on its validation score or change inference's explicit artifact-ID selection.

**Reason:** The Research / Models page should expose existing records without upgrading self-reported metadata into verified evidence or silently changing model selection.

## D-039 — Matched walk-forward model comparison

**Status:** Accepted
**Decision:** Compare supported models, including the momentum baseline, only on the same session/symbol rows from all five purged development folds and the fixed absolute five-session open-to-open return target. For manifest-scoped training jobs, use every safe signal session in the declared development interval and use the manifest's actual holdout dates only as the embargo boundary; do not reserve a second percentage of development data. Report per-fold MSE/MAE, sample-weighted pooled MSE/MAE, paired MSE deltas versus momentum, and best/median/worst fold MSE with its range. Never evaluate or include the final holdout. Mark caller-supplied predictions and their diagnostics unverified; do not describe the report as profitability, statistical significance, or automatic model-promotion evidence.

**Reason:** Matched chronological rows make relative prediction errors comparable while keeping the final holdout untouched and preserving the existing explicit model-activation rule.

## D-040 — Market-data retention eligibility

**Status:** Accepted
**Decision:** Provider terms and plan coverage were reviewed on 2026-10-12 and refreshed on 2026-10-13. Tiingo Starter and trial access must not feed QuantLab's persistent market-data store: Tiingo's [current terms](https://app.tiingo.com/tos/) prohibit persistent retention of both source data and derived products on those plans. The API ingestion route uses the structured `TIINGO_RIGHTS_REVIEW_JSON` operator attestation described in D-060; it does not verify the provider plan. Set local retention to true only when the active plan permits it, and remove retained data when required by cancellation or downgrade terms. The Colab training runner likewise requires a dated human review permitting source-data retention and derived-model storage; the manifest does not verify the provider plan. Alpaca Basic provides historical bars and corporate-action endpoints. Its [Terms and Conditions](https://files.alpaca.markets/disclosures/library/TermsAndConditions.pdf) limit Content to personal, noncommercial use and restrict copying/uploading to another computer for publication, distribution, or commercial enterprise without consent; the [current customer agreement](https://files.alpaca.markets/disclosures/library/AcctAppMarginAndCustAgmt.pdf) separately restricts reproducing, distributing, selling, or commercially exploiting market data without written consent. Neither document clearly grants QuantLab's durable local-retention, derived-feature/model, or Colab-processing rights, so do not persist Alpaca Basic data absent written authorization. The [historical-data API](https://docs.alpaca.markets/us/docs/historical-api) and [corporate-actions API](https://docs.alpaca.markets/us/reference/corporateactions-1) expose technically relevant coverage and ex-date/rate fields, but API availability is not a storage grant. Alpha Vantage's daily-adjusted API is premium, and its raw daily endpoint limits free keys to the latest 100 records while full history is premium, which is insufficient for QuantLab's 200-session inference warmup and multi-year backtests ([Alpha Vantage terms](https://www.alphavantage.co/terms_of_service/), [API docs](https://www.alphavantage.co/documentation/)). Twelve Data's [Basic plan](https://twelvedata.com/pricing) lists real-time US equities/ETFs and internal non-display use; its paid Grow tier lists EOD global equities/ETF data, and its [terms](https://twelvedata.com/terms) make retention dependent on the subscription tier and upstream provider restrictions. Basic is not a verified free historical source for QuantLab's persistent daily-history workflow. Market Data's [free-account documentation](https://www.marketdata.app/docs/account/free-accounts/) lists one year of history at 24-hour delay, but its [terms](https://www.marketdata.app/terms/) require deletion when a subscription ends and restrict altering or adapting data; we did not find clear permission for durable local retention of both source data and derived outputs. HF Data Library offers technically relevant US daily OHLCV, but its [terms](https://hfdatalibrary.com/pages/terms) restrict use to academic/educational research and prohibit relying on data for trading decisions; its CC BY license does not override those limits. Its [data overview](https://hfdatalibrary.com/pages/data) confirms coverage only, not commercial or personal trading rights. No official Stooq terms were found that establish durable local storage and personal trading-app use. Do not treat free access or personal-use language as storage permission. Keep T021 incomplete until a free historical source with terms compatible with the product's local persistence model is verified, or an eligible licensed plan is explicitly chosen.

**Provider review update (2026-10-12):** EODHD's [current terms](https://eodhd.com/financial-apis/terms-conditions) explicitly permit qualifying non-professional users to store, manipulate, and analyze data for private, non-commercial purposes, so this is a storage-compatible personal-use candidate. Its [Free Starter plan](https://eodhd.com/lp/historical-eod-api) is limited to one year of history and 20 API calls per day. Its [EOD endpoint](https://eodhd.com/financial-apis/api-for-historical-data-and-volumes) reports raw OHLC, a split/dividend-adjusted close, and split-adjusted volume; its docs warn market data may be inaccurate and some prices are indicative and unsuitable for trading. This does not verify suitability for QuantLab's multi-year backtests, liquidity sizing, and paper-trading workflows, so do not select it as the production source on this evidence alone. This is not a legal or feed-quality determination. Keep T021 incomplete until a free source meeting both the product's history and quantitative-use needs is verified or an eligible licensed plan is explicitly chosen.

**Provider review update (2026-10-12):** Massive Stocks Basic lists free U.S. end-of-day coverage, two years of history, five API calls per minute, and corporate actions on its [pricing page](https://massive.com/pricing?product=stocks). Its [custom-bars API](https://www.massive.com/docs/rest/stocks/aggregates/custom-bars) returns OHLCV and says its default adjustment is for splits; raw bars require `adjusted=false`. Massive's [Market Data Terms](https://www.massive.com/legal/market-data-terms-of-service), incorporated by its [individual terms](https://www.massive.com/legal/individuals-terms-of-service), limit the grant to personal, non-business, non-commercial use; they make data display-only by default and require a license for non-display investment-strategy use. They also restrict copying or uploading data to another computer or medium for specified publication, distribution, or business purposes without prior written consent. These terms do not establish the durable local retention and Colab processing rights needed by QuantLab's training/backtest workflow. This is a product-compatibility assessment, not a legal determination; do not select Massive Basic absent a written license that permits the intended use.

**Provider review update (2026-10-12):** SimFin's [Free plan](https://www.simfin.com/en/prices/) advertises five years of chart history and delayed bulk downloads, but its current plan comparison lists OHLC and adjusted-close fields while leaving the separate trading-volume row blank. The public [API schema](https://github.com/SimFin/simfin/blob/master/simfin/names.py) defines split-adjusted volume, but does not establish free-tier entitlement to volume. SimFin's [Free/Basic license](https://www.simfin.com/en/commercial-license/) limits use to personal research and restricts sharing and transfer; the terms do not clearly authorize uploading source data to Colab. QuantLab requires volume for liquidity limits and verified cloud-processing rights, so SimFin is not selected on this evidence. This is a product-compatibility assessment, not a legal determination.

**Provider review update (2026-10-13):** OHLC.io's current [Free EOD offering](https://ohlc.io/data/historical-stock-prices) lists five years of daily OHLCV, 2,500 credits/day, and seven fixed symbols (AAPL, NVDA, JNJ, PEP, MSFT, SPY, QQQ); its [pricing](https://ohlc.io/pricing) describes this tier as testing-only/personal-use and excludes other ETFs, so it does not cover the broad product universe. The API documents raw, split-adjusted, and total-return bars, but its [terms](https://ohlc.io/terms) grant only a limited right for plan-permitted uses and no express durable-source-retention, derived-artifact, or Colab-processing permission. It is not selected absent broader coverage and written clarification. StashGamma advertises 15 years of daily OHLCV, but its [terms](https://www.stashgamma.com/terms) prohibit derivative works without permission and do not establish storage or cloud-processing rights. This is a product-compatibility assessment, not a legal determination. Keep T021 open until written terms or an eligible plan cover the required history, volume, local retention, derived features/model artifacts, and Colab processing.

**Provider review update (2026-10-13):** Alpaca's current [Basic plan table](https://docs.alpaca.markets/us/docs/about-market-data-api) lists free U.S. stocks/ETFs and historical data since 2016, and its [FAQ](https://docs.alpaca.markets/us/docs/market-data-faq) says historical SIP requests older than 15 minutes are available without a subscription. A separate [historical-data guide](https://docs.alpaca.markets/us/v1.1/docs/historical-stock-data-1) says IEX is the only feed usable without a subscription, so the published feed guidance is inconsistent. The current [Terms and Conditions](https://files.alpaca.markets/disclosures/library/TermsAndConditions.pdf) and [customer agreement](https://files.alpaca.markets/disclosures/library/AcctAppMarginAndCustAgmt.pdf) do not clearly establish QuantLab's durable local retention, derived model artifacts, or Colab processing rights. Alpaca is not selected absent written clarification covering both the free historical feed and intended processing/storage. This is a product-compatibility assessment, not a legal determination.

**Provider review update (2026-10-13):** OHLC.dev is a separate service from OHLC.io. Its [Basic plan](https://ohlc.dev/pricing) advertises historical coverage and global assets with 500 requests per month, while its [terms](https://ohlc.dev/terms) limit free access to personal, testing, and development workflows and prohibit reselling or redistributing raw data. The published pages do not specify durable source-data retention, derived-feature/model retention, or Colab processing rights, and the API overview does not establish the required corporate-action semantics. It is not selected on this evidence. This is a product-compatibility assessment, not a legal determination.

**Reason:** The local DuckDB/Parquet product requires durable market history, trading volume for liquidity controls, and non-display computation. Tiingo's current free Starter/trial terms do not allow persistent storage, EODHD's free plan has not been verified as adequate for the required quantitative use, Massive Basic does not grant the required strategy-use rights on its current standard terms, and SimFin's free volume entitlement and Colab transfer rights remain unverified. This supersedes D-008's free-tier retention assumption while keeping the Tiingo adapter available for eligible plans.

**Provider preference update (2026-10-18):** The user does not have a Tiingo subscription and prefers Alpaca as the next historical-data candidate. This selects an assessment target, not permission to ingest or retain Alpaca data. Keep T021 open and the synthetic-only milestone unchanged until the user's actual Alpaca plan/feed access and rights for durable local storage, derived artifacts, and Colab processing are verified. No provider-backed training or data upload is authorized by this preference alone. This is a product workflow decision, not a legal determination.

**Alpaca rights refresh (2026-11-02):** The current Alpaca disclosures index links the market-data API plan page, Terms and Conditions, and customer agreement. Basic data access is technically free for U.S. stocks/ETFs, with historical data since 2016, but this does not confirm the user's account/feed entitlement. The terms limit Content to personal, non-commercial use, require advance written notice before making a User Application available to others, and restrict copying/uploading to another computer or server for publication, distribution, or commercial enterprise without express consent. The customer agreement separately restricts reproducing, distributing, selling, or commercially exploiting market data without written consent. These documents do not clearly grant QuantLab's durable local-retention, derived-feature/model, or Colab-processing rights; keep T021 and provider-backed training blocked pending plan-specific written clarification and review. No live provider request or data transfer was made. This is a product-compatibility reading, not a legal conclusion. Sources: [disclosures index](https://alpaca.markets/disclosures), [Terms and Conditions](https://files.alpaca.markets/disclosures/library/TermsAndConditions.pdf), [customer agreement](https://files.alpaca.markets/disclosures/library/AcctAppMarginAndCustAgmt.pdf), [Market Data API](https://docs.alpaca.markets/us/docs/about-market-data-api).

## D-041 — Local browser origin boundary

**Status:** Accepted
**Decision:** The local API accepts browser-origin requests from the production app only at `http://127.0.0.1:8765`. Development may add one explicitly configured HTTP loopback origin through `QUANTLAB_DEV_FRONTEND_ORIGIN`; reject non-loopback, credential-bearing, path-bearing, or otherwise non-canonical origins. Requests without an `Origin` header remain available to local clients; browser origins outside the allowlist receive 403 before API handling. Do not enable credentials or broad wildcard CORS.

**Reason:** The local-only service needs a constrained browser boundary that supports the installed static app and local Next.js development without granting arbitrary websites access to mutation endpoints.

## D-042 — Synthetic first-run demo

**Status:** Accepted
**Decision:** Provide an explicit user-triggered local demo using deterministic synthetic daily bars, clearly labeled `synthetic` / `generated`, plus a baseline strategy with point-in-time XNYS eligibility, D-004's 20% maximum ETF weight, and an included SPY benchmark series. Preflight the complete generated range and strategy name before writing; fail with conflict if existing records would be overwritten or the strategy name is occupied. Do not treat generated prices as historical evidence or send them to a provider.

**Reason:** A fresh installation can demonstrate the strategy-to-backtest flow without licensed market data while preserving existing user data and provenance labels.

## D-043 — Development and production compute allocation

**Status:** Accepted
**Decision:** Write and maintain source code, dependencies, and Git history in the local Mac workspace, then sync through the private QuantLab repository. Use free Google Colab for substantial training, tuning, large backtests, preprocessing, expensive tests, Linux integration, and compatible static frontend builds; use GPU acceleration when beneficial with CPU fallback, and persist source and artifacts outside temporary runtimes. Colab must execute the same `quantlab_core` package used by the local app. Use short macOS ARM64 CI and targeted local acceptance checks for platform compatibility; use included runner quotas only and stop before billable usage unless the user explicitly authorizes it. Production runs entirely on the Mac with the static frontend, FastAPI, SQLite, DuckDB/Parquet, ingestion, inference, ordinary backtests, optimization, paper trading, jobs, and monitoring. Heavy retraining may use the existing Colab export/train/import workflow; production never depends on an active Colab session. This allocation does not change any existing quantitative, security, deployment, or product requirements.

**Reason:** Local development keeps the implementation and production environment aligned, while free Colab supplies substantial development compute without making production depend on remote runtime availability.

## D-044 — Editable local-paper exposure limit

**Status:** Accepted
**Decision:** Settings may lower the local simulated-paper per-symbol exposure limit from 20% to 0%, persisted in SQLite and applied by the existing shared pre-trade risk check. The setting cannot exceed D-004's 20% hard ceiling; seed new databases at 20%, and fail closed if the stored value is absent or invalid. A change does not liquidate holdings or cancel already accepted orders; new buys use the updated limit and sells remain governed by the existing sell checks. This setting does not configure Alpaca paper or live trading.

**Reason:** The user can tighten local paper risk without changing the shared quantitative ceiling or introducing a separate execution policy.

## D-045 — Local provider and broker credential storage

**Status:** Accepted
**Decision:** On macOS, Settings may save or clear the Tiingo token and Alpaca paper API key/secret in the user's default Keychain through the Security framework. Resolve each credential from its environment variable first, then Keychain; other platforms use environment variables only, and credential writes fail closed when macOS Keychain is unavailable. The local API accepts mutations only from loopback clients. Never return credential values to the browser, persist them in application files/databases, log them, or place them in `quantlab_core`. This does not alter Tiingo retention authorization, enable live trading, or change D-033's paper-only broker contract.

**Reason:** Persistent local credentials belong in the operating system's secret store, while environment overrides keep development, CI, and Colab workflows reproducible.

## D-046 — Backtest performance metric conventions

**Status:** Accepted
**Decision:** Keep the `annualized_return` artifact key for compatibility and present it as CAGR, computed as `(ending equity / starting equity) ** (252 / observed daily intervals) - 1`. Treat the risk-free and Sortino target rates as zero. Annualize sample standard deviation of daily returns by √252; Sharpe is mean daily return divided by daily sample deviation and multiplied by √252. Sortino uses the square root of the mean squared negative daily returns across all observed intervals and is unavailable with fewer than two returns or no downside observations. Maximum drawdown is measured from the running equity peak; Calmar is CAGR divided by absolute maximum drawdown and is unavailable when drawdown is zero. Turnover is cumulative filled buy-plus-sell notional divided by mean daily equity, without annualization. Exposure is mean daily `(equity - cash) / equity` for this long-only portfolio. Net portfolio P/L is final minus initial equity, including cashflows and open-position marks. Win rate is the share of nonzero sell fills with positive FIFO-realized P/L; realized P/L includes buy and sell fees and pro-rata dividends on held lots, while splits adjust share quantities and preserve lot basis. Open positions do not count as wins or losses. Benchmark-relative return is strategy total return minus SPY total return. Tracking error is sample deviation of aligned daily active returns times √252; information ratio is mean daily active return divided by its sample deviation times √252. Metrics with insufficient observations or a zero denominator are null. For the buy-and-hold SPY series, turnover is zero after its initial valuation, exposure is one, and win rate is null.

**Reason:** Explicit conventions make reported strategy and benchmark statistics comparable and prevent undefined values or partially closed positions from being presented as stronger evidence than they are.

## D-047 — Cloud-processing rights attestation

**Status:** Accepted
**Decision:** Dataset manifests and model-comparison envelopes use v2 and require a human `cloud_processing_allowed` boolean attestation alongside the existing source-retention and derived-artifact permissions. Training and comparison fail closed unless all required permissions are affirmatively attested. The field records the operator's review only; it does not prove provider terms, plan eligibility, or legal permission, and it does not change provider or data-source policy.

**Reason:** Cloud training must require an explicit review of cloud processing while keeping the limits of that attestation clear.

## D-048 — Offline local-data reset

**Status:** Accepted
**Decision:** Provide `quantlab reset-data` as an offline-only operation. Reject a symlinked configured data root, open the canonical data root without following path-component symlinks, and refuse to cross mounted filesystem boundaries. Acquire the service-operation lock before the instance lock, validate only fixed managed database files and data directories, preview their file count and size, and require the exact phrase `DELETE QUANTLAB DATA` before removal. Recheck the root and managed snapshot after confirmation. Reset removes the managed SQLite database and all managed data areas, including local paper accounts, orders, and fills; it preserves the app installation, configuration/lock files, Keychain credentials, unmanaged files, and backup archives outside `QUANTLAB_DATA_DIR`. Colab/Drive artifacts and external backups remain separate copies. Keep backups required by provider terms out of QuantLab's active data directory and remove those copies separately when required.

**Reason:** Offline locking prevents active workers from writing while the reset runs, while fixed-path validation and explicit confirmation make the irreversible scope reviewable.

## D-049 — Manifest-scoped walk-forward holdout

**Status:** Accepted
**Decision:** When a training dataset manifest already separates development and final-holdout intervals, build T061's five expanding validation folds from all labeled development signal dates whose `open[t+6]` target ends before the manifest holdout. Pass the declared XNYS holdout dates to the shared splitter as a boundary only; never load or score holdout bars in the comparison. Keep the existing D-021 trailing-15% behavior for callers that do not provide a separate manifest holdout. Retain the six-session training-label purge and the seven-session validation-to-holdout signal gap.

**Reason:** A separately declared final holdout already supplies the untouched evaluation boundary. Reserving another 15% of development would discard usable development history without increasing protection for the actual holdout.

## D-050 — Private local application data

**Status:** Accepted
**Decision:** Create QuantLab's managed data root and managed subdirectories with owner-only permissions (`0700`). On startup, tighten an existing managed data root to `0700` so SQLite, market data, model artifacts, and local paper-trading records are not traversable by other local accounts. This applies to the configured QuantLab data root, including an explicit `QUANTLAB_DATA_DIR`; it does not change permissions outside that root.

**Reason:** QuantLab stores account and strategy data locally, so the managed application data should default to the current macOS user's access only.

## D-051 — MarketParquet provider assessment

**Status:** Assessment; provider not selected
**Decision:** Do not select MarketParquet's free sample for T021. Its published offer is one year of EOD history free and a $79 one-time archive through 2000. Stock/ETF OHLCV is split-adjusted with adjusted volume; dividends are not embedded. Public documentation does not establish complete structured corporate-action factors sufficient to reconstruct raw executable bars, including spin-offs and stock dividends. The license describes private-cloud/local storage and derived model rights for archive owners, while stating the license is granted on payment for an archive; free-sample rights remain unclear, and Colab is not named as a processor. Evaluate the paid archive only after explicit purchase authorization, written Colab-processing permission, and confirmation of raw-bar/action completeness. This records a provider assessment, not a legal conclusion. See [pricing](https://marketparquet.com/pricing), [documentation](https://marketparquet.com/documentation), [data quality](https://marketparquet.com/data-quality), and [data license](https://marketparquet.com/license).

**Reason:** The product needs reproducible raw execution-price history, documented corporate actions, and confirmed rights for its local and Colab workflows before adopting a source.

## D-052 — Additional historical-data source assessment

**Status:** Assessment; providers not selected
**Decision:** Do not select Yahoo Finance, FMP, or DataCedar for T021 on the public evidence reviewed. Yahoo Finance requires Gold for offline CSV downloads, and Yahoo's US terms prohibit using data to create a competing database, archive, or feed. FMP lists daily history on its current plan, but its published terms do not clearly establish durable-cache, derived-dataset, or Colab-processing rights. DataCedar documents raw/adjusted bars and split/dividend factors, but no public terms were located establishing durable-retention or model/Colab rights. This is a cautious product-compatibility assessment, not a legal conclusion. See [Yahoo CSV help](https://help.yahoo.com/kb/finance-for-web/SLN2311.html), [Yahoo US terms](https://legal.yahoo.com/us/en/yahoo/terms/otos/index.html), [FMP pricing](https://site.financialmodelingprep.com/developer/docs/pricing), [FMP terms](https://site.financialmodelingprep.com/terms-of-service), and [DataCedar documentation](https://datacedar.com/docs).

**Reason:** Published feature availability alone does not establish compatibility with QuantLab's historical-data retention, derived-data, and Colab workflow requirements.

## D-053 — Alpaca order lifecycle normalization

**Status:** Accepted
**Decision:** Preserve Alpaca's documented unresolved lifecycle statuses (`new`, `accepted`, `pending_new`, `pending_cancel`, `pending_replace`, `partially_filled`, `done_for_day`, `accepted_for_bidding`, `stopped`, `suspended`, and `calculated`) as locally active orders. Derive the local fill state from the reported filled quantity: zero is accepted, a partial amount is partially filled, and the full requested quantity is filled. Map documented terminal statuses explicitly; continue to reject unknown status strings and contradictory fill quantities. Keep these orders visible to reconciliation and emergency-stop cancellation attempts rather than failing the entire broker order listing on a recognized status. This does not change pre-trade limits or permit blind resubmission of an unresolved order. See [Alpaca order lifecycle](https://docs.alpaca.markets/us/docs/orders-at-alpaca).

**Reason:** A newly documented but unresolved provider status must not hide other live broker orders from local risk controls. Quantity-based normalization preserves filled exposure while the broker remains authoritative for the unresolved lifecycle.

## D-054 — Training source revision metadata

**Status:** Accepted
**Decision:** When the Colab training wrapper supplies its validated full Git object ID, embed it in the portable model bundle manifest. Keep the training-result schema stable: it already carries the complete model-bundle SHA-256, which links the result to the bundle metadata. On local import, store and display the source revision from that content-addressed bundle. Continue marking imported provenance unverified. A matching Git SHA and bundle hash are consistency metadata; they do not prove authorship, execution, or that the identified code produced the model. Preserve compatibility with existing bundles that have no source revision.

**Reason:** The prior sidecar-only revision could become separated from the model and result. Embedding the optional revision in the bundle makes it travel with the artifact without implying independent verification or breaking old bundle imports.

**Verification follow-up (2026-10-21):** Keep the app/release source SHA distinct from the bundle's training source SHA. Require the app SHA to match its checkout or release manifest, validate and report the bundle's own full revision, and permit a portable bundle from an earlier pinned training revision when its schema and reference predictions pass. The two hashes are separate consistency metadata, not provenance proof.

## D-055 — Daily performance observation cadence

**Status:** Accepted
**Decision:** When a backtest has more than one equity snapshot, require every snapshot to follow the previous snapshot by exactly one XNYS session before calculating daily returns or annualized metrics. A single-snapshot backtest remains valid with the undefined annualized statistics specified by D-018 and D-046. Benchmark bars must continue to align to those exact snapshot sessions.

**Reason:** D-018 and D-046 annualize observed close-to-close intervals as daily observations. Accepting a gap would silently treat a multi-session move as one daily return and misstate volatility, Sharpe, tracking error, and annualized return.

## D-056 — Backtest result payload integrity

**Status:** Accepted
**Decision:** Include a SHA-256 digest of the canonical serialized `result` and `performance` payloads in each backtest manifest before deriving the run ID. On read, verify the manifest/run-ID relationship and recompute the payload digest; reject artifacts whose payload is changed or whose manifest lacks this digest. Existing artifacts without the digest are not readable by the new verifier and require regeneration from their source inputs.

**Reason:** A manifest-only run ID did not bind the persisted equity, fills, or performance values to the artifact identity. Hashing the payload digest through the manifest preserves D-019's manifest-derived run ID while detecting payload edits.

## D-057 — Explicit historical-data refresh

**Status:** Accepted
**Decision:** Keep incremental ingestion as the default: fetch missing XNYS sessions and overlap the latest stored session. Provide an explicit full-selected-range refresh that re-fetches and upserts every requested session, so users can reconcile older raw-bar or corporate-action corrections that the latest-session overlap cannot observe. Persist this choice on the queued ingestion job and show the slower full-range behavior in the Market Data UI. Do not change provider-rights attestations or make historical refresh automatic.

**Reason:** An incremental overlap cannot discover a correction to an already stored session outside that overlap. Re-fetching the chosen interval makes that correction observable while leaving normal updates incremental and allowing the operator to control larger provider requests.

## D-058 — Monotonic broker order snapshots

**Status:** Accepted
**Decision:** Under D-036, compare each persisted broker-order snapshot with the next remote snapshot before replacing canonical state. Order identity and request fields must remain unchanged; cumulative filled quantity may not decrease; average fill price must remain unchanged when cumulative quantity is unchanged and may update only when additional shares fill. Allow accepted orders to remain accepted or progress to partial, filled, canceled, or rejected; allow partially filled orders to remain partial or progress to filled or canceled. Treat filled, canceled, and rejected snapshots as immutable terminal states, including their fill quantity, average fill price, and rejection reason. Apply the same progression check to cancel responses while allowing an active order to become canceled or to fill during the cancel race. Any regression or contradiction is a mismatch: preserve the last canonical snapshot, latch the emergency stop, and do not clear it until reconciliation is consistent.

**Reason:** Identity-only matching could overwrite confirmed execution state with a stale or contradictory broker snapshot. Monotonic fill checks preserve accepted broker fills, permit legitimate cancellation races, and fail closed on state regression.

## D-059 — Databento is not the free production source

**Status:** Accepted
**Decision:** Do not select Databento's `EQUS.SUMMARY` as the free historical-data adapter. Its feed is technically relevant, but its historical access is usage-priced; the $125 sign-up credit is shared by the team and expires after six months. Public materials reviewed do not establish the durable local storage, derived-model retention, and Colab-processing rights required by this product. Do not make paid requests or process real data through this candidate without explicit user authorization and a verified dataset license. Keep T021 open.

**Reason:** A temporary credit does not provide a reproducible, ongoing no-cost source. The daily summary also includes post-market volume, which must be accounted for before treating it as equivalent to regular-session input. This is a product-fit decision, not a legal determination. See [feed specification](https://databento.com/docs/venues-and-datasets/equs-summary), [credit and usage pricing](https://databento.com/docs/faqs/usage-pricing-and-data-credits), and [licensing overview](https://databento.com/blog/introduction-market-data-licensing).

## D-060 — Persisted ingestion rights-review snapshots

**Status:** Accepted
**Decision:** Require FastAPI Tiingo ingestion to use a structured operator review containing the provider, plan tier, Tiingo terms URL, review date, and independent local-retention, derived-artifact, and cloud-processing booleans. Permit local ingestion only when local retention is affirmatively attested and the plan-tier label is not Starter or trial. Record the exact review with the durable job and require the same valid review when the worker begins; changing or removing it stops queued work. Copy the canonical review onto newly fetched daily bars, preserve it in DuckDB/Parquet, expose it as an unverified operator attestation, and include its content in backtest input fingerprints and readable run manifests. Historical bars without a review remain null; training accepts both legacy and extended bar schemas and never treats this metadata as a feature. Treat the review as an operator attestation rather than a terms or plan check. Direct shared-core ingestion and store writes remain caller-managed until a provider-rights contract can be applied without blocking generated test fixtures.

**Reason:** A durable job needs traceable permissions for the work it will perform, and changes to the configured review must take effect before queued data is fetched and persisted.

## D-061 — Change-based verification with preserved release gates

**Status:** Accepted
**Decision:** Keep all code editing/refactoring, dependency changes, and Git/repository work on the local Mac. Use free Colab for model training and tuning, GPU experiments (with CPU fallback), large backtests, feature generation and preprocessing, expensive tests, Linux integration, and compatible static builds/release artifacts; run targeted compatibility checks and production locally on macOS ARM64. Keep the finished application self-contained on the Mac, with Colab optional for future heavy retraining through the existing export/train/import workflow. Treat Colab as ephemeral: sync a pinned full SHA from the private repository and persist source, reports, model bundles, and build artifacts outside temporary runtimes. Do not provision paid infrastructure. Select local and Colab checks by change type: documentation-only changes and non-executable run evidence under `artifacts/colab` receive `git diff --check <full-base-sha>...<full-source-sha>` locally and do not require a Colab sync; frontend changes receive typecheck, static build/export validation, and a targeted browser check once per affected UI section; backend changes receive focused API tests, and `quantlab_core` changes receive focused shared-core tests. Both backend and quant-core changes also receive a focused integration test for the affected boundary (such as API, storage, ingestion, or inference) or a targeted browser flow; shared-core test files are classified into the quant-core tier. Mixed changes run the union of their tiers. For changes with a Colab tier, the Colab verification-plan cell uses `scripts/colab_verification_plan.py` to compare a full base SHA with the pinned source SHA and print changed paths and the union of required checks; it does not mark checks passed or replace the release gates. Every local and Colab run is pinned to its full source SHA; each Colab check writes a full-SHA log and JSON result record with its command, exit status, and elapsed time. The manifest enumerates release gates and keeps skipped checks pending. Record both artifact paths under the task, and leave a check pending if either artifact cannot be recovered. Keep the full Python suite with `pytest --durations=20`, Ruff, full browser smoke, synthetic historical backtest, setup from a separate clean runtime, and macOS ARM64 acceptance as release gates. Run the serial full suite and Ruff in separate Colab cells so either gate can be recorded if the other fails. Review and record the top-20 duration profile against its full source SHA before considering pytest parallelism; keep pytest serial until test isolation is empirically demonstrated. Do not interrupt an in-progress pinned Colab run: keep implementing locally, record that run's results against its SHA, then advance the runtime and run focused checks at the new SHA. Reuse compatible dependencies and Chromium in an active free Colab runtime, while retaining a separate clean-runtime setup release check. That clean-runtime gate validates exact-SHA sync, preflight, locked toolchain/dependency and Chromium setup, and package/kernel imports; record full-suite, Ruff, browser-smoke, synthetic-backtest, and ARM64 results as separate checks.

**Pinned-check guard:** Before and after every Colab check and before advancing revisions, require default `git status --porcelain` to be empty. This includes untracked, non-ignored files, preventing extra source from being tested under a clean pinned SHA. Keep generated logs, manifests, and datasets outside the source clone or ignored as runtime outputs.

**Reason:** Change-based checks shorten feedback without treating focused results as release acceptance. Exact revisions and explicit pending states preserve reproducibility and prevent skipped gates from being reported as passing.

## D-062 — Vertical workflow milestones

**Status:** Accepted
**Decision:** Organize implementation into narrow end-to-end vertical deliverables that cross existing task IDs without changing or replacing the approved 92-task backlog. Each vertical has explicit inputs, user-visible outputs, quantitative and persistence checks, and separately recorded Colab/Linux and macOS ARM64 evidence. Use synthetic fixtures when source-data rights are unresolved; label them synthetic-only and make no predictive-performance claim. Pin each run to its exact full source SHA and record artifact/input hashes and durable run IDs separately. Do not treat a vertical pass as completion of the wider tasks or release gates it touches.

**Reason:** A complete, reviewable workflow gives useful acceptance evidence while preserving broader product, financial-correctness, security, and release requirements.

## D-063 — Vertical delivery sequence after model portability

**Status:** Accepted
**Decision:** Complete the existing synthetic Ridge portability slice first, verify its registered-model backtest integration next, then proceed to the local simulated paper-order lifecycle already covered by T074–T080. For the paper-order milestone, accept only a generated-bar account flow that records an emergency-stop rejection, restarts the API while the stop is active, verifies the stop and rejection persist, and confirms a distinct post-restart order is rejected and persisted before clearing the stop. Then require a fresh order eligible on the next XNYS session, a simulated raw-open fill and position, cash equal to opening cash less fill cost under the explicit zero-fee simulator, a position mark matching the exact close bar for the account's reported data session, and cash-plus-position equity reconciliation after API restart. Keep simulated orders inside the local broker; do not add live execution or treat the milestone as acceptance of the optional Alpaca-paper adapter. Record Colab/Linux and macOS ARM64 results separately against their exact source SHAs.

**Reason:** This sequence moves one complete workflow boundary at a time while keeping local execution, risk controls, persistence, and broker-mode boundaries explicit.

**Sequencing update (2026-10-20):** The paper-order milestone remains required across T074–T080, but its earlier immediate-next ordering is superseded by D-067 and D-069. Complete the fixture-only Alpaca ingestion vertical and production static-export packaging vertical first; retain all paper-order acceptance criteria above for the later milestone.

## D-064 — Gated Alpaca raw-bar ingestion candidate

**Status:** Accepted
**Decision:** Expose Alpaca alongside Tiingo and default both the Market Data UI and new API requests to Alpaca; Tiingo remains available when explicitly selected. Require an exact Alpaca operator review containing plan label, feed, official terms URL, review date, and separate local-retention, derived-artifact, and cloud-processing attestations; only affirmative local retention enables local ingestion. Recheck the unchanged review when queued work starts, bind the selected feed to that snapshot, use the saved Alpaca account keys, and fail without falling back to another provider. Keep raw Alpaca OHLCV as the execution price basis. The adapter retrieves all documented corporate-action groups over a broad process-date interval and filters locally by the action's ex/effective date, but maps only cash dividends with explicit USD currency and forward/reverse splits into the existing ledger fields. It fails closed for unsupported in-range or undatable events, unit splits, and absent, empty, or non-USD dividend currency. The REST `data_quality=complete` snapshot can omit incomplete events, processing can be delayed, and REST has no update/delete tombstones; full-range refresh can reconcile the returned snapshot but cannot guarantee complete correction/deletion capture or historical coverage. Do not combine adjusted prices with separate action cashflows. The operator review is not proof of terms, feed entitlement, or legal permission. Keep T021 incomplete and prohibit provider-backed training or Colab transfer until the required raw/action-adjusted training inputs and affirmative derived-artifact and cloud-processing rights are independently established. See the [Alpaca Corporate Actions REST reference](https://docs.alpaca.markets/us/reference/corporateactions-1), [Market Data OpenAPI specification](https://docs.alpaca.markets/us/openapi/market-data-api.json), and [Corporate Actions Events stream](https://docs.alpaca.markets/us/reference/subscribetocorporateactioneventssse).

**Amendment (2026-10-21):** The user lacks a Tiingo subscription and directed the project to shift its provider default to Alpaca. Requests that omit `provider` now select Alpaca; old clients may receive a gated 503 until Alpaca credentials and the required rights review are configured. Explicit Tiingo requests and all review, credential, and no-fallback checks remain unchanged.

**Reason:** A provider preference can guide integration work without authorizing data use or weakening the product's price-adjustment, persistence, and compute-rights requirements. See the [Alpaca market-data authentication and plan documentation](https://docs.alpaca.markets/us/docs/about-market-data-api).

**Rights-review note (2026-10-20):** Alpaca's current [Terms and Conditions](https://files.alpaca.markets/disclosures/library/TermsAndConditions.pdf) classify market data as Content, state that Content is for personal/non-commercial use, and restrict copying or uploading it to another computer, server, or medium for publication/distribution or commercial enterprise without express prior written consent. That text does not clearly resolve personal Mac retention, retention of derived artifacts, or processing on Colab. The current [Customer Agreement](https://files.alpaca.markets/disclosures/library/AcctAppMarginAndCustAgmt.pdf) incorporates the Nasdaq and NYSE market-data agreements where data is provided; their current terms and this account's exact market-data entitlement have not been verified. The [Market Data API plan documentation](https://docs.alpaca.markets/us/docs/about-market-data-api) describes technical access, not a storage or cloud-processing grant. Keep real-data ingestion, retained derived results, and Colab transfer gated pending written clarification. This is a product-rights gate, not a legal determination.

## D-065 — Verify Colab static-export receipts as a pair

**Status:** Accepted
**Decision:** Import a Colab static-export ZIP together with its JSON receipt. Verify the receipt schema, archive filename and SHA-256, full source revision marker, extracted file count, and deterministic source-content SHA-256 before staging the export. Retain the legacy explicit-hash importer for existing handoffs. Treat the receipt as file-integrity evidence only; it does not prove that Colab performed the build or that its output is trustworthy. Mac packaging must still match the export's embedded revision to the current committed source and run its own acceptance checks.

**Reason:** Pairing the artifacts removes manual hash transcription and detects mismatched or altered export contents while keeping exact-SHA release checks and the evidence boundary explicit.

## D-066 — Fail closed on unverified corporate-action completeness

**Status:** Accepted
**Decision:** Treat every Alpaca bar as `snapshot`, even when the corporate-actions REST response reports `data_quality=complete`; that value describes a returned snapshot and does not guarantee end-to-end completeness because action events can be delayed. Use `unknown` as the safe default for legacy or unattested feeds. Assign `verified` only when explicit completeness evidence or an attestation supports the relevant data and interval. Fail closed for action-sensitive raw-price features, raw-volume calculations exposed to split risk, covariance calculated from raw inputs, and ledger/backtest calculations unless their required action coverage is `verified`. Fully adjusted inputs may support calculations that do not rely on the action ledger. Keep T021 open for provider rights and completeness review.

**Reason:** A provider's snapshot label is not proof that all economically relevant actions have arrived; explicitly separating snapshot, unknown, and verified provenance prevents incomplete raw inputs from silently entering action-sensitive analysis.

## D-067 — Alpaca snapshot ingestion as the fixture-only second vertical

**Status:** Accepted
**Decision:** Following the synthetic Ridge portability vertical, prioritize the Alpaca market-data ingestion workflow as a fixture-only second vertical, then production static-export packaging as the third. Keep acceptance fixture-only until the user's actual Alpaca plan and retention, derived-artifact, and Colab-processing rights are independently reviewed. Cover the queued API's positive path with isolated test-only rights fixtures and require the production route to fail closed without an actual review and credentials. The browser acceptance runner must not fabricate an affirmative review: it feeds mocked provider responses through shared `quantlab_core.ingest_daily` with in-process placeholder adapter keys and a fixture-only, nonaffirmative review object whose local-retention, derived-artifact, and cloud-processing flags are all false. The UI labels this synthetic record as an unverified operator attestation that establishes no legal clearance. The queued production request runs without configured review or provider credentials and returns 503. Cover supported raw-bar and corporate-action mapping, rejection of unsupported or ambiguous actions without partial writes, full-range snapshot reconciliation, DuckDB/Parquet persistence, and fail-closed behavior of action-sensitive consumers when status is `snapshot`. Interpret Alpaca daily-bar timestamps in `America/New_York`, require midnight at the session boundary, and reject other wall times; Alpaca defines daily timestamps by the New York day ([Market Data FAQ](https://docs.alpaca.markets/us/v1.4.2/docs/market-data-faq)). Any positive rights-review object used in isolated tests proves no actual provider entitlement. Do not use real Alpaca credentials/data or run provider-backed training as part of this vertical; keep T021 open until rights and corporate-action completeness meet product requirements. Record focused Colab/Linux and macOS ARM64 evidence separately at their exact source SHAs; release gates remain pending unless exact verified evidence already exists.

**Reason:** Alpaca is the user's preferred next provider candidate because Tiingo is unavailable to them, while mock-only acceptance lets the local ingestion and safety boundary be completed without implying data rights or completeness.

**Verification method:** `scripts/verify_alpaca_fixture_vertical.py` patches the shared Alpaca provider's HTTP boundary with deterministic paginated fixtures, seeds stale rows, then calls shared `quantlab_core.ingest_daily` with in-process placeholder adapter keys and a fixture-only, all-false review object to exercise the Market Data UI's explicit unverified-attestation warning and verify API/UI/DuckDB/Parquet parity. The record grants no permissions and uses a nonresolving example URL. The queued API path has no configured review or provider credentials and still returns 503. This fixture-display coverage establishes no provider rights. Separate focused API tests cover the queue's positive path using isolated fixture review data. This focused fixture integration is distinct from the full browser smoke release gate. Focused Colab/Linux and macOS ARM64 results must be recorded against their exact source SHAs.

## D-068 — Report corporate-action coverage separately from bar completeness

**Status:** Accepted
**Decision:** The market-data quality response reports counts of stored rows marked `unknown`, `snapshot`, and `verified`; display those counts in the Market Data panel. Keep the existing `valid` field limited to session coverage, duplicates, and unexpected rows. Corporate-action status describes action-data completeness for the interval and is separate from provider-rights review and data provenance. Generated synthetic histories may be marked verified because their action data is known by construction; for operator-supplied imports, `verified` is an operator attestation, not independent proof. The report must not promote snapshot or unknown rows or weaken action-sensitive consumer gates.

**Reason:** Operators need to see which persisted rows remain ineligible for raw action-sensitive analysis without conflating corporate-action coverage with bar-session completeness or provider entitlement.

## D-069 — Synthetic Ridge, fixture ingestion, and packaging sequence

**Status:** Accepted
**Decision:** Sequence the next verticals as synthetic Ridge training through shared `quantlab_core.run_training_job`, export in free Colab, then hash-verified model import, registration, activation, and forecast-only inference on macOS ARM64; Alpaca snapshot ingestion using fixtures only; then static-export packaging. The training fixture must use a distinct strict manifest and generated-only bars without provider-rights attestations; this does not relax Tiingo/provider dataset validation. For the T061 synthetic diagnostics acceptance only, import the matching training-result JSON after registering its strict generated-only manifest and matching model bundle; the resulting record remains unverified and is workflow evidence only. Its declared hashes do not prove Colab execution, input contents, provider entitlement, data rights, or model performance. Ridge acceptance creates no orders and makes no performance claim. Keep provider-backed training-result import blocked until local-retention, derived-artifact, and Colab-processing rights are independently verified. Preserve all 92 task IDs and leave every release gate pending unless exact-SHA evidence already verifies it.

**Reason:** This advances portable synthetic evidence and provider-boundary implementation without treating fixture authorization as data rights or partial milestone checks as release acceptance.

**Verification (2026-10-24 UTC, exact source SHA `f5b462daab9e95598b0468da3eb2b9aa62621c9a`):** the free-Colab synthetic Ridge workflow trained and exported a source-bound model bundle and comparison; the matching local macOS ARM64 package imported, registered, activated, and ran forecast-only inference with persistence across API restart. The model-bundle SHA-256 is `5fab45334437b6996a4a43fa69ebdef3cb690f710a4a79d8d1353a929bb82eb9`; the Colab archive SHA-256 is `39adb67767387326e6494c433c2e7436de8ee6f91b4f34977e7d7f2f789a90c3`; the Mac package report SHA-256 is `63a6774d18374edaf168b9049f55488ab7e3b22e6ac6f5be3b3c7cb67067e819`. This is synthetic portability evidence and makes no performance claim. At the time of this report, Mac Research / Models browser import and training-result display remained unverified; later packaged-app and manual forecast observations are recorded under T061 in TASKS.md. The Alpaca fixture exercised six mocked requests and persisted three DuckDB plus three Parquet rows; queue processing failed closed without rights/credentials. It provides no real-data, entitlement, retention, derived-artifact, Colab-processing, or action-completeness evidence. T021 remains open. Release-wave run `20261024T054303Z-6c5d21fa` is pinned to this SHA: the serial suite passed 753 tests in 379.18s, Ruff passed in 0.37s, and full browser smoke passed in 111.28s; the synthetic historical backtest was last observed running, but its result has not been recovered and remains pending; separate clean-runtime setup remains pending.

**Follow-up Alpaca fixture verification (2026-10-24 UTC; exact source SHA `79307a35c6cfd3a6918a8238f65a950e3dfc9d07`, free Colab CPU, run `20261024T223420Z-2791eda6`):** the fixture-only browser/API runner and the two focused change-tier checks passed. Six mocked provider calls persisted three DuckDB and three Parquet rows; the gated ingestion endpoint returned 503 without credentials or rights review. The [evidence archive](artifacts/colab/verification/quantlab-alpaca-fixture-79307a35c6cf-20261024T223420Z-2791eda6-evidence.zip) has SHA-256 `09e0abd6b7e08a40b7c07d3bbed002334d46568bc6882ebf937086b059515455`. The evidence proves fixture workflow behavior only. T021 remains open for provider entitlement, retention, derived-artifact, Colab-processing, and corporate-action completeness; the full Python profile, Ruff, full browser smoke, synthetic historical backtest, separate clean-runtime setup, and macOS ARM64 release acceptance remain pending at this SHA. The later Mac Research / Models browser observations are recorded under T061 in [TASKS.md](TASKS.md).

## D-070 — Preserve signal-close portfolio diagnostics in backtest artifacts

**Status:** Accepted
**Decision:** Record each rebalance's actual portfolio weights and cash marked from the signal-session close before the next-session target is applied. Persist optimizer expected return, risk, gross turnover, estimated cost, and sector look-through with that event, using five-session units and signal-date operator-supplied classifications. Historical artifacts created before these fields existed must display them as unavailable. Keep these simulation snapshots separate from current paper-account holdings; sector exposure remains unavailable when its point-in-time classifications are missing.

**Reason:** Operators need to compare the state the optimizer observed with its next-session target and recorded constraints without presenting historical backtest values as current holdings or implying independent sector-data provenance.

## D-071 — Require adjusted Alpaca inputs for provider-backed training

**Status:** Accepted
**Decision:** Keep existing Tiingo v2 and synthetic manifest formats compatible. Alpaca training uses a strict v3 manifest binding the exact feed, `adjustment=all`, input hashes, and dated affirmative retention, derived-artifact, and Colab-processing attestations. Every Alpaca bar must identify the same provider/feed/adjustment, preserve raw OHLCV fields, and provide complete adjusted OHLCV and adjusted volume from `provider_api`; price features and training labels use adjusted values, while the `dollar_volume` liquidity feature remains raw `close × volume` as required by D-026. Training labels use adjusted opens without a raw fallback. Fully adjusted training inputs do not establish a complete corporate-action ledger and must not be promoted from `snapshot` to `verified` or used as execution prices. This contract does not clear real-data use: keep provider-backed training and artifact retention pending until the account entitlement and applicable rights are independently reviewed, as required by D-067 and D-069.

**Reason:** Supporting the user's Alpaca candidate requires an explicit price basis without weakening raw execution, action-completeness, or provider-rights gates.

**Verification (2026-10-23 UTC, exact source SHA `09a82c28d61e3ad6c5402abff02cdff031764ff5`):** the split-crossing regression confirms the shared training target equals the adjusted-open return and differs from the raw-open return. The local macOS ARM64 test passed 1 test in 3.46s; the free Colab CPU focused selection passed 6 tests in 11.29s with `pytest --durations=20`. Provider credentials were unset and no provider calls were made. [Colab evidence archive](artifacts/colab/verification/quantlab-d071-adjusted-label-09a82c28d61e-20261023T064758Z-09a82c28-evidence.zip), SHA-256 `2ebb556ceebc0aa82a9060b874381364df8e5a02cc9a9ce5f64ebbf1956135b6`; [Mac record](artifacts/macos/verification/quantlab-d071-adjusted-label-09a82c28d61e3ad6c5402abff02cdff031764ff5-20261023T065030Z.json), SHA-256 `e1d83c8ce61c9544586b54e7b35b41bdf4c7111105150a7cc7d67fb67c53eb12`. This validates the synthetic training-price basis only; provider rights and real-data training remain pending.

## D-072 — Allocate QuantLab development and compute by environment

**Status:** Accepted
**Decision:** Write, refactor, inspect, debug, and version QuantLab code locally on the Mac. Keep a single shared `quantlab_core` package for training, inference, features, risk, and portfolio logic. Use the selected private QuantLab GitHub repository to sync exact source revisions and persistent run artifacts to free Google Colab. Run training, tuning, large backtests, preprocessing, expensive tests, Linux integration, and compatible static builds in Colab; make each run reproducible, record its full source SHA, and keep important artifacts outside the temporary runtime. Avoid substantial development-time Mac compute when the workload can reasonably run in Colab. Verify macOS ARM64 compatibility in CI within included usage and through targeted local acceptance; do not incur paid runner or cloud usage without approval. Production must run entirely on the Mac with the static Next.js frontend, FastAPI, SQLite, DuckDB/Parquet, ingestion, feature generation, inference, ordinary backtests, portfolio optimization, paper trading, background jobs, and monitoring. Colab remains optional for heavy model retraining through the export/train/import workflow.

**Verification tiers:** For every check, pin and record the exact tested SHA. Docs-only changes get an exact-range diff check. Frontend changes get typecheck, static build, and a targeted browser check. Backend or quant-core changes get focused tests and relevant integration checks. Full Python tests, browser release smoke, deterministic synthetic backtest, clean-runtime setup, and macOS ARM64 acceptance remain release gates; skipped checks stay pending. Profile the serial suite with `pytest --durations=20` before considering parallelism, and parallelize only after test isolation is verified. Reuse installed dependencies and Chromium in an active compatible Colab runtime, while preserving a separate clean-runtime release check.

**Active milestone allocation (2026-11-07):** Implement the single next vertical locally. At one committed full source SHA, run its focused Linux integration, static frontend, and browser tiers in free Colab, then verify the same SHA with focused macOS ARM64 checks. Keep these change-based results separate from release gates; do not mark skipped or unrecovered checks passed.

**Reason:** Local-first implementation preserves a usable Mac development loop, Colab supplies free compute for substantial development workloads, and the finished product remains independent of an active notebook session.

**Current docs-only static-export and Mac package evidence (2026-10-23 UTC, exact source/app/export SHA `04a9b1abb91b40317df7615673d9f0011135dea3`, base SHA `09a82c28d61e3ad6c5402abff02cdff031764ff5`):** the planner classified `TASKS.md` and `DECISIONS.md` as docs-only, and the exact-range local diff check passed. The active free Colab CPU reused installed dependencies and Chromium; the 19-file static frontend built in 37.76s and passed export validation in 0.07s. Receipt-bound export SHA-256 `c8107a3f6d87d360d39a7b776e644c4dd2a773bdc5f3c31e64e2ae50ee3b56fe`, content SHA-256 `c8cff69bcfa04965619e6c3fcb9168f3426b085de71fdfbb2fb77fc76118daaa`; [export and receipt](artifacts/colab/verification/static-export-04a9b1abb91b40317df7615673d9f0011135dea3-20261023T074301Z-3235b802/), outer handoff SHA-256 `310a995d79b5f7cf39ee96aaa901083fb4f913edc8abcccdd1a38daa9fdd8750`. The exact-export macOS ARM64 package smoke passed reproducible builds, offline dependency installation, byte-identical static serving, model import/inference and restart persistence, SQLite persistence, backup/restore, and clean shutdown; see the T090 release log. At exact SHA `04a9b1abb91b40317df7615673d9f0011135dea3`, the serial Python suite passed 753 tests in 255.25s (257.278s command elapsed) with `pytest --durations=20`; Ruff found two notebook style findings and failed at that SHA; the focused degraded-worker Settings browser flow passed in 5.77s. The [Colab evidence archive](artifacts/colab/verification/release-04a9b1abb91b40317df7615673d9f0011135dea3/quantlab-release-evidence-04a9b1abb91b40317df7615673d9f0011135dea3-20261023T075947Z-830283f9.zip), SHA-256 `e01d6c26bee43acf4f42d26fc50c3d1829becd7b28c1d1f77c1220810469d0e6`, retains manifests and logs; the notebook lint fixes are local and need a newer-SHA Ruff check. Full browser smoke, deterministic synthetic historical backtest, clean-runtime setup, and current-SHA ARM64 CI remain pending. The Mac package result is partial acceptance only. A targeted macOS ARM64 Chrome Settings check also passed against the same app/export SHA, verifying the online API, live worker diagnostics, 140.0 KB storage scan, and empty service-log state; see [Settings acceptance record](artifacts/macos/verification/quantlab-settings-browser-04a9b1abb91b40317df7615673d9f0011135dea3-20261023.json), SHA-256 `90268ff655bcdd930b468694bbd1ae841a329bedbba9b5b239ac3105dc55f4fa`. The full production browser walkthrough remains pending.

**Large-backtest coverage:** Preserve the deterministic equal-weight baseline and add a separate mean-variance scenario after the full five-session covariance warmup. The release check must exercise shared-core optimization with signal-session forecasts, ledger weights/equity, liquidity and transaction costs, then validate finite diagnostics, next-session execution, 20% target position caps, 10% minimum target cash, and reconciled target/observed allocations. These settings describe the synthetic verification fixture, not changed production defaults. Synthetic output establishes pipeline behavior only; it does not establish market performance or provider rights.

**Current exact-SHA portability evidence (2026-10-24 UTC, app/export SHA `7d60005b4dd1a13a7b2ae0d4bbc2cb8d393f45df`):** free Colab CPU built and validated the 19-file static export; the Mac ARM64 compatibility and synthetic model-portability checks passed, and Chrome showed forecast-only inference for `QLSMOKE` with no orders. The synthetic bundle was trained at `f5b462daab9e95598b0468da3eb2b9aa62621c9a`, so this verifies current-app compatibility with an earlier bundle, not a single-SHA training-to-inference run. The separate clean-runtime setup, fresh locked dependency installation, and current-SHA ARM64 CI remain pending; the active-runtime suite, Ruff, full browser smoke, and synthetic backtest passed at the current source SHA. See T090 and its acceptance record.

**Current-source Portfolio acceptance (2026-10-25 UTC, exact app SHA `f02fbdb728c35d36cf404821102c60ec740e39e3`):** free Colab CPU passed 21 focused harness tests and the one-test Portfolio provenance regression; it built and validated the static frontend, then passed the targeted browser/API workflow in 117.72s with persisted result checks after API restart. The first browser attempt failed because the static export was absent, then passed after the export build at the same SHA. The serial full-suite profile passed 758 tests in 521.33s with `pytest --durations=20`; its top 20 durations were reviewed, and pytest stayed serial because test isolation remains unverified. See [Colab evidence archive](artifacts/colab/verification/quantlab-verification-f02fbdb728c35d36cf404821102c60ec740e39e3-20261024T223420Z-2791eda6-evidence.zip) (SHA-256 `e02f28d274dfa968f0307a5ac481792cc6dc05ec3de98450b9f766bdccb5e10e`) and [profile summary](artifacts/colab/verification/quantlab-verification-summary-f02fbdb728c35d36cf404821102c60ec740e39e3-20261024T223420Z-2791eda6.json). On macOS ARM64, generated synthetic QLPORT data completed a mean-variance run with nine persisted optimizer events. Chrome showed the run ID, final session, allocation method, input fingerprint, and simulated equity/cash; after API restart and browser reload these persisted values remained visible, and the result matched the API export. The [Mac acceptance record](artifacts/macos/verification/quantlab-portfolio-f02fbdb-20261025T0030Z.json) and Colab run `20261024T223420Z-2791eda6` hold the platform results. No provider credentials or orders were used; this is synthetic workflow evidence and makes no performance claim. The Python release gate passed; Ruff, full browser smoke, deterministic synthetic historical backtest, separate clean-runtime setup, and full macOS ARM64 acceptance remain pending and are tracked in T010 and T067/T068.

## D-073 — Strategy-to-backtest as the next vertical

**Status:** Accepted
**Decision:** After the synthetic Ridge training/export/import/inference vertical, make T049 the next end-to-end workflow: import and activate a synthetic model, create and verify a model-backed strategy, complete a shared-core backtest bound to that strategy snapshot, and verify risk/accounting diagnostics plus result persistence through browser reload and API restart. Record free-Colab/Linux and macOS ARM64 outcomes separately at their exact SHAs; use no provider data and make no performance or order-execution claim. T021 fixture evidence remains intact, and T090 packaging/release acceptance remains required; selecting T049 for the next implementation vertical does not waive either task or any release gate. The acceptance criteria remain under the existing T049 ID in `TASKS.md`.

**Sequencing update:** This chooses T049 for immediate vertical work after the user's model milestone; it supersedes earlier ordering of immediate next implementation work in D-063/D-069 without changing their quantitative, provider-rights, packaging, or release requirements.

**Sequencing update (2026-10-27):** The corrected T049 model-version validator and exact-SHA Colab/Linux strategy-to-backtest browser acceptance passed at `cb38402867148c4216336aa20a2ce70b8f598b03` (run `20261027T031535Z-64edd1ce`); see the SHA-bound evidence and five pending release gates under T049. Next, build and receipt a static export for the updated source revision, then complete the packaged macOS ARM64 browser walkthrough under T090 using this same T061 model. Keep T049 and T090 open until the Mac flow passes; Colab/Linux success does not establish Mac packaging or browser acceptance.

**Completion update (2026-10-27):** The packaged macOS ARM64 Chrome workflow passed at exact app/export SHA `f56e8ee9f59bf1bd8791caba108db84a7297b19b`, using the T061 synthetic Ridge bundle. It completed the strategy-bound mean-variance backtest, portfolio and inference checks, local simulated paper replay, restart/reload persistence, and clean shutdown. The Colab/Linux T049 browser workflow passed separately at exact SHA `cb38402867148c4216336aa20a2ce70b8f598b03`. T049 is complete; T090 remains open for its separate full release gates. See the acceptance record and result hashes under T049/T090 in `TASKS.md`.

**Current-source follow-up (2026-10-30):** after the synthetic T057 Ridge model and T049 selector fix, the T049 browser/API backtest passed in fresh free Colab CPU at exact app SHA `a7e1edaecb4d20a8208fd26dd82332766b805dd6`, using bundle SHA `7c56ff81efce59213ec87c44e71a3ecd5bc633bc777c111d58ba571f8d2d4053` from model source SHA `88f4ab40ec9db695decddba078e445b6270d23d4`. The verified archive, run ID, and file hashes are recorded under the current-source T049 milestone in `TASKS.md`. This follow-up does not replace the historical acceptance above; current-SHA macOS ARM64 T049 acceptance and broader T090 release gates remain pending.

**Reason:** The registered-model backtest is the next useful boundary after portable inference and validates that model outputs remain correctly bound to strategy configuration, risk controls, and durable results in the local application.

**Artifact continuity for D-073:** Use the T061 bundle `41a1321b961eaf0134b9d0f56ca79949a7f0f656c067c4ce035e49c23a8df43f` trained from source SHA `1e355441ee2f9c2c32a79dcd1dc3709234bcccbf`; its synthetic final holdout runs `2023-05-09`–`2023-06-26`. T049's pre-existing fixed smoke bundle is a different artifact and does not satisfy this handoff. Validate the expected bundle hash and training provenance, and require the backtest to start strictly after the declared holdout ends.

## D-074 — Gate the next training-result vertical on provider rights

**Status:** Accepted
**Decision:** The next distinct model-data vertical is the T055-to-T060 bounded-search, experiment-tracking, reproducible-training, portable-export, and Research / Models import workflow. Its acceptance must use one immutable provider snapshot with independently reviewed source-retention, derived-artifact, Colab-processing, and corporate-action coverage; create and record a deterministic run at a full source SHA on free Colab without using final holdout observations; export and import the linked experiment, report, and model; then verify Mac ARM64 inference parity, synthetic/unverified provenance labeling as applicable, persistence after restart, and no orders or targets. Keep the existing task acceptance criteria in `TASKS.md` authoritative.

**Gate:** The synthetic Ridge path validates portability and inference, and the generated synthetic HPO path validates diagnostic import plumbing; neither substitutes for this provider-backed result-import workflow. T021's provider eligibility and rights reviews are not complete. The user lacks Tiingo access and identified Alpaca as a candidate, but that is not a rights attestation or authorization to process provider data. Do not fetch or upload provider data until the required reviews and an eligible snapshot exist. Continue T090 release gates and other independent backlog work while this vertical is gated; use no paid compute or runners without approval.

**Reason:** This advances the next distinct training-and-import capability without treating synthetic fixtures or API access as evidence of provider rights, permitted cloud processing, or market performance.

## D-075 — Continue with the durable backtest workflow

**Status:** Accepted
**Decision:** After the exact-SHA T061 synthetic comparison and LightGBM HPO workflow at `0b71e65c5478307f9fbbfb30058378e3dd191de2`, advance the independent T046/T047 backtest workflow while provider-backed training-result import remains rights-gated. T046's focused worker/submission API regression passed 9 tests in both free Colab Linux and macOS ARM64 at that SHA. Continue T047 with a real API/browser flow that submits and persists a synthetic completed run, verifies the matching result/export after reload and API restart, and records Colab and Mac results separately. A route/navigation check with fixture responses does not satisfy that acceptance. Use synthetic inputs only, preserve the 92-task backlog, and keep full release gates and packaged Mac acceptance pending until their exact-SHA evidence passes.

**Reason:** The worker and UI workflow can progress independently of provider rights while preserving the local-only production execution requirement and the existing quantitative acceptance gates.

## D-076 — Keep the Dashboard unchanged; correct persisted-summary browser assertions

**Status:** Accepted
**Decision:** The T042 timeout came from two harness defects, not a Dashboard rendering or API failure. The visible synthetic run label was exposed as live-region text rather than the `status` role's accessible name, and the harness then read only the `<strong>` heading while checking date/equity text rendered in a sibling span. Match text within the status role, then read the full `.equity-empty` summary panel; keep the Dashboard UI unchanged.

**Evidence:** The final free-Colab exact-SHA run at `95bb06f8189b86e18e27bba59d8dfd2bc9727876` passed the backend change plan, focused regression, static build/export validation, and targeted Overview flow (`20261102T212911Z-c174e65b`). Earlier exact-SHA failures at `eddf740ac0c4d5ede80edb091a27d1b53a1e2376` and `d36ab0a410cf7752d334d8576f1971c45ab4230b` remain recorded as failed diagnostic attempts under T042. The final manifest/log/T087/archive hashes and local-transfer status are in the T042 summary file and task record.

**Reason:** The rendered heading and persisted API result were already correct. The smallest fix was to make the acceptance harness query the live region's text and read the full persisted-summary panel, preserving exact date and equity checks without changing product behavior.

## D-077 — Revalidate the fixture-only Alpaca vertical at the current SHA

**Status:** Accepted
**Decision:** The T021/T043 fixture-only ingestion vertical previously passed at exact source SHA `750465ba4d59dfdadbb02f8bcfa3bcc41c4a0fec`. At `893032c413ec691fa7b2f8c91974562d41006cea`, its focused Colab revalidation also passed on free CPU: the change plan, notebook-setup and Git-plan tests, static build/export validation, six action-sensitive tests, and deterministic mocked Alpaca ingestion through DuckDB/Parquet. The same SHA passed two focused mocked API/storage-boundary tests on macOS ARM64 with provider credentials and review settings unset. The request-to-worker-to-status-to-DuckDB/Parquet-to-UI readback path, fixture boundary, and acceptance criteria are defined in the “Next milestone” section of `TASKS.md`. Production without configured review or credentials must fail closed; test-only review metadata authorizes no real data use. No real provider request, credentials, data, broker order, or provider-backed training is part of this work. Keep the Colab archive pending until it is confirmed persistent outside temporary `/content`. After preserving it, continue T090 static-export and packaged-Mac/browser acceptance.

**Sequencing:** This revalidation supersedes prior immediate-next ordering in D-073 through D-075. The earlier c9 run failed before the fixture vertical because its action-sensitive selector named a nonexistent node. The corrected-SHA Colab fixture flow and focused macOS ARM64 API/storage checks now pass at `893032c413ec691fa7b2f8c91974562d41006cea`; the browser acceptance verifier is Linux-only, so the corresponding Mac browser flow remains pending. T090 static-export and packaged-Mac/browser acceptance is the next vertical after the Colab evidence archive is preserved. This changes sequencing only; task requirements and acceptance criteria remain in force.

**Gate:** The fixture results demonstrate local data plumbing only. They do not establish Alpaca entitlement, durable-retention, derived-data, Colab-processing, or corporate-action completeness; snapshot status is not a completeness proof. Keep T021 and T026 open until rights and interval-specific action completeness are independently cleared. The Colab archive's local persistence, Mac browser flow, full Python suite, Ruff, full browser smoke, deterministic synthetic historical backtest, clean-runtime setup, included-quota ARM64 CI, and packaged release acceptance remain pending. Preserve all 92 task IDs, exact-SHA reporting, change-based tiers, and the no-paid-infrastructure rule.

**Reason:** The UI and storage workflow can advance without pretending a free plan or a test review grants provider rights; the next work stays useful while the real-data gate remains unresolved.
