# Colab verification — `c1c1fced54c7e87e314862007eaac8d2e241d700`

- Date: 2026-10-17
- Runtime: free Colab CPU; reused the active runtime
- Baseline: `695e1b9464040ce4c292049d11d5426d3a0dce63`
- Source SHA: `c1c1fced54c7e87e314862007eaac8d2e241d700`
- Run ID: `20261017T115010Z-8e609f75`
- Manifest: `/content/quantlab-verification-c1c1fced54c7e87e314862007eaac8d2e241d700-20261017T115010Z-8e609f75.json`
- Log: `/content/quantlab-verification-c1c1fced54c7e87e314862007eaac8d2e241d700-20261017T115010Z-8e609f75.log`

## Change-based checks

The final Colab plan compared the full baseline SHA above with the pinned source SHA and classified the changed paths as `docs, backend`. It selected a local exact-range diff check, focused backend tests, and a relevant integration check or targeted browser flow. The initial plan execution inherited the older `3ea38ee43bb71cdb8fddb9c39ae645d7f211c524` baseline; the plan was rerun against `695e1b9464040ce4c292049d11d5426d3a0dce63`, which is authoritative for this follow-up delta.

| Check | Result | Elapsed |
|---|---|---:|
| `git diff --check 695e1b9464040ce4c292049d11d5426d3a0dce63...c1c1fced54c7e87e314862007eaac8d2e241d700` (local) | PASS | — |
| Colab change-based plan, baseline `695e1b9464040ce4c292049d11d5426d3a0dce63` | PASS | 0.17s |
| Focused Python tests: notebook setup, verification plan, browser smoke helpers, and synthetic-backtest notebook regression | PASS, 55 passed | pytest 2.78s; runner 4.12s |
| Ruff (`uv run --python 3.12.10 ruff check .`) | PASS | 0.06s |
| Targeted Paper Trading browser check | PASS; heading and desktop/mobile navigation verified | 14.13s |

The active checkout reattached after a kernel restart, advanced to the exact source SHA, and reported unchanged dependency manifests. Python/Node dependencies and Chromium were reused. The previous targeted Paper Trading HTTP 403 was fixed and the browser check now passes at this SHA.

## Release gates

| Gate | Status at this SHA |
|---|---|
| Full serial Python suite with `pytest --durations=20` | PENDING; not rerun at this SHA |
| Ruff | PASSED |
| Full browser smoke | PENDING |
| Deterministic synthetic historical backtest | PENDING |
| Clean-runtime setup in a separate free Colab runtime | PENDING |
| macOS ARM64 acceptance | PENDING |

The prior full suite at `695e1b9464040ce4c292049d11d5426d3a0dce63` produced 569 passed and one failed in 349.04s (manifest runner 353.19s); Ruff also failed at that SHA. Those outcomes remain attached only to that SHA. The corrected test harness and Ruff findings passed focused checks at this SHA, but the full suite remains a release gate and was not rerun. Keep pytest serial because isolation has not been empirically verified. No parallelism or paid infrastructure was used.
