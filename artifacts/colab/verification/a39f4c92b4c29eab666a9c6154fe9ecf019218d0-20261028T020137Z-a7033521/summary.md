# Colab verification: `a39f4c92b4c29eab666a9c6154fe9ecf019218d0`

- Run ID: `20261028T020137Z-a7033521`
- Base SHA: `128bad0fa799483c6db271c5e9a60218103236d5`
- Runtime: free Colab CPU
- Result: focused checks completed; targeted Research / Models browser check failed
- Evidence: `verification.json`, `verification.log`
- Downloaded evidence SHA-256: JSON `2104979ccd703cdebcfaa1bc204b39ff464ae8cf67d8fa23ad7972e9519235f0`; log `8b2b2b0928456225d39151089c9c87b2edea55236910d8fa3cea82c00f226a70`

## Checks

| Check | Result |
|---|---|
| Change-based plan | Passed; docs, frontend, backend, and quant-core tiers selected |
| Focused Python tests | Passed; 7 tests, 33.22 s |
| Focused API integration | Passed; 2 tests, 38.49 s |
| Focused frontend unit tests | Passed; 12 tests |
| Changed-file Ruff | Passed |
| Frontend typecheck | Passed; 13.64 s |
| Frontend static build and export validation | Passed; build 59.24 s |
| Synthetic model-comparison workflow | Passed; generated-only, 6.85 s |
| Synthetic HPO diagnostic | Passed; generated-only, 5.65 s |
| Targeted Research / Models browser check | Failed; 11.65 s |

The browser failure was `ValueError: synthetic model comparison output has unexpected files`. The workflow wrote HPO report and candidate artifacts into the model-comparison directory, whose loader requires the expected comparison files. This did not test or establish provider-backed market performance. The generated HPO report is explicitly labeled `synthetic_only_not_market_evidence` and `unverified`.

The verification cell stopped at that failure, before creating its consolidated evidence ZIP. The original manifest and log were downloaded from Colab and retained here. The browser harness fix and targeted retry are pending at a newer exact SHA.

## Release gates

All remain pending at this SHA: serial full Python suite with `pytest --durations=20`, full Ruff, full browser smoke, deterministic synthetic historical backtest, clean-runtime setup, and macOS ARM64 acceptance.
