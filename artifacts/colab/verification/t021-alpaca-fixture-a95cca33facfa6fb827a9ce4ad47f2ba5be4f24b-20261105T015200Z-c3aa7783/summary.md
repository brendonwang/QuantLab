# T021 fixture attempt at a95cca33

- Source SHA: `a95cca33facfa6fb827a9ce4ad47f2ba5be4f24b`
- Colab run: `20261105T015200Z-c3aa7783` (free CPU, active runtime)
- Baseline: `dc23f509740b95d15fed3800cf94e29e4d1c3563`; the change plan passed as `docs, backend`.
- Passed: static build (79.81s) and export validation (0.17s).
- Failed: the focused T021 check used the invalid pytest selector `tests/test_quantlab_core_ledger.py::test_unverified_corporate_action_status_is_rejected`; the test is a method on `PortfolioLedgerTests`. Pytest ran no tests, so the fixture browser/API flow did not start. The same focused local selection passed 4 tests when the class-qualified node was used.
- No provider credentials or rights-review variables were present. No live provider request was made. This is a notebook test-selection error, not a product-behavior result.
- Evidence archive: `quantlab-verification-evidence-20261105T015200Z-c3aa7783-134c5a19.zip`, SHA-256 `c978e19db87a5e825e61a1c531fbb04fa554b94b9cf9cae0a8e2152ace008332`.
- Manifest SHA-256: `1351f25da2bd89757ca0568fab649a37d4e20447faf337bf9fc15444598f3668`; log SHA-256: `589f950d2e8e218006d79d6996c60037d4c20ca7bb22129cdd0fabee8f2bf421`.
- Full suite/profile, Ruff, full browser smoke, deterministic historical backtest, clean-runtime setup at this SHA, and macOS ARM64 acceptance remain pending. The T021 fixture integration remains pending for a corrected source SHA.
