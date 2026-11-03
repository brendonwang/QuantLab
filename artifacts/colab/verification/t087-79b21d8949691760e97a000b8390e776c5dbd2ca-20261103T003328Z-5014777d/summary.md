# T087 browser-flow verification: `79b21d8949691760e97a000b8390e776c5dbd2ca`

Free Colab x86_64 reused the active runtime's locked dependencies and Chromium. Focused strategy-lifecycle and model-backtest smoke contract tests passed (2 passed, 95 deselected, 4.79 seconds); changed-file Ruff passed (0.11 seconds).

The full browser smoke passed in 111.66 seconds. It covered strategy create/edit/duplicate/archive, synthetic model import and registration, activation and inference, a model-selected mean-variance backtest with result/export/run ID persistence across API restart, backtest comparison, local simulated paper fill and account-history persistence across API restart, backup/restore/reset commands, and mobile navigation state. This is synthetic-only evidence and makes no market-performance claim.

The source delta from the prior browser-flow attempt changes only the smoke harness and its source-contract test, so no frontend build was repeated. The frontend typecheck, static build/export validation, and targeted Market Data and Strategies checks passed at exact parent SHA `c1ea7788b38612fad461d1a36b38678bbfbab7b7`.

Full Python suite, full Ruff, deterministic synthetic historical backtest, clean-runtime setup, and macOS ARM64 acceptance remain pending at this SHA. T087's 320px/390px all-section responsive acceptance also remains open.

Colab manifest SHA-256: `4d64bf1a11db76e2d071a2e0198460ceefe56b2e3dcb60bacbde3d8763bf996b`.
Colab log SHA-256: `723b9d193e401253269f5493892d06f7cd950263f5a031ea33f2b4b21c1dea37`.
Evidence archive SHA-256: `91a456222c7d8e056e1f806e965aaa107e675530f05b246cd4447f3a69024581`.
