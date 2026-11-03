# T087 verification: `c1ea7788b38612fad461d1a36b38678bbfbab7b7`

Free Colab x86_64 reused the active runtime's installed dependencies and Chromium. The change-based plan passed. Node market-data accessibility tests passed (9 tests); the strategy browser-smoke contract passed (1 test); changed-file Ruff passed; frontend typecheck, static build, static-export validation, and targeted Market Data and Strategies browser checks passed.

The full browser smoke failed after 47.46 seconds at model-backed backtest submission (`HTTP 422`). This run's harness did not print the response body. The flow advanced beyond the earlier duplicate-name strategy-row failure and reached the model-backed submission. A diagnostic rerun at `e5afbe51a05d90e0cbf7f010d21ff9a5b85cf970` identified the response as `{"detail":"strategy configuration is invalid"}`; the lifecycle helper had added parentheses to a synthetic eligibility-source label rejected by the existing validator. The correction is recorded and retested at a later SHA.

Full Python suite, full Ruff, synthetic historical backtest, clean-runtime setup, and macOS ARM64 acceptance remain pending at this SHA. The failed full browser gate is not passed.

Evidence archive SHA-256: `1ff15c63614ee39649f40fb7c7f5e450c8927195b46ed10054ba0613cb204dad`.
