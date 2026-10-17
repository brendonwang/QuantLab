# QuantLab change-based Colab verification

- Run: `20261017T215335Z-bf6b7bc5`
- Base SHA: `0527d8819257d52674e8719a7843147a5b34f50e`
- Source SHA: `f9921510ed967cd239e885451e15376d93539fa3`
- Runtime: free Colab Linux CPU; no paid infrastructure
- Dependencies: active locked Python and frontend dependencies reused; manifests unchanged
- Browser: Playwright 1.63.0 / Chromium v1243 cache reused
- Parallelism: serial; test isolation remains unverified

## Results

| Check | Status | Seconds |
| --- | --- | ---: |
| Change-based plan | Passed | 0.14 |
| Diff check | Passed | 0.02 |
| Focused quant-core and API tests | Passed | 50.39 |
| Focused browser harness | Passed | 0.52 |
| Focused Ruff | Passed | 0.09 |
| Market Data frontend tests | Passed | 0.16 |
| Frontend typecheck | Passed | 12.71 |
| Frontend static build | Passed | 57.95 |
| Static export validation | Passed | 0.07 |
| Targeted Market Data browser flow | Passed | 8.28 |

Release gates remain pending at this SHA: serial full Python suite with
`pytest --durations=20`, full Ruff, full browser smoke, deterministic synthetic
historical backtest, setup in a separate clean Colab runtime, and macOS ARM64
acceptance. Skipped checks are pending; no test parallelism was used.

Colab generated `/content/quantlab-market-data-f9921510ed967cd239e885451e15376d93539fa3-20261017T215335Z-bf6b7bc5.zip`
with SHA-256 `e1317bedeae8b6f4b0e1a4cced0aa19604afc40166e06e19ca059f4bebf7f5d5`.
The Chrome download did not return a local file path, so persistence of that ZIP
is unconfirmed; this report preserves the run metadata and results locally.
