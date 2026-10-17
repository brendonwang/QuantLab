# QuantLab change-tier Colab run

- Date: 2026-10-17 UTC
- Run ID: `20261017T225539Z-11a43ff5`
- Base SHA: `5ca4eaa8149f9ac6c6e5f35b050d54347b526c47`
- Tested source SHA: `2fc7ce42fcef7f3b9aa234488f1a65c63d64dedc`
- Runtime: free Colab Linux CPU; no paid infrastructure
- Execution: serial; test isolation remains unverified
- Environment: reused compatible installed dependencies and Chromium v1243; checkout clean before and after checks

## Results

Passed: change-tier plan (0.10s), exact-range diff check (0.01s), focused API progress tests (6.46s), Linux lifecycle unit tests (3 passed, 0.48s), Linux lifecycle integration (9.83s), focused browser-harness tests (0.48s), changed-file Ruff (0.02s), Strategies Node regression (0.20s), web typecheck (4.37s), static frontend build (57.75s), and static export validation (0.07s).

Failed: the targeted Strategies browser flow (6.60s). The harness used a page-wide `Start date` label that matched two inputs. This is a harness selector ambiguity, not evidence of an application regression. A scoped locator fix and regression test are being checked against a newer SHA.

Pending at this SHA: serial full Python suite with `pytest --durations=20`, full Ruff, full browser smoke, deterministic synthetic historical backtest, and separate clean-runtime setup. The local macOS ARM64 verifier passed separately against this source SHA using isolated temporary data; staged production package and browser acceptance remain pending. Skipped checks remain pending.

## Persistent evidence

- Archive: [`quantlab-change-checks-2fc7ce42fcef7f3b9aa234488f1a65c63d64dedc-20261017T225539Z-11a43ff5.zip`](quantlab-change-checks-2fc7ce42fcef7f3b9aa234488f1a65c63d64dedc-20261017T225539Z-11a43ff5.zip)
- Archive SHA-256: `a2dd8511324eabeb2f01cd5e6e88940ff3b80ae99ee73a961f80e774b5a636f5`
- The archive contains the per-run JSON manifest and text log.
