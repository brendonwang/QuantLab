# Colab Market Data browser verification

- Base SHA: `15bb80e90c19ed8750ce7681d05190f506576e34`
- Source SHA: `74c32f37c61f86593c081a126563bc75399a6c24`
- Environment: existing free Colab CPU runtime; compatible Python/Node dependencies and Chromium were reused. The static export from `15bb80e90c19ed8750ce7681d05190f506576e34` was reused because the new changes only touched the browser harness and documentation.
- Change plan: passed in 0.13s; selected docs and backend/workflow tiers. Skipped release checks remained pending.
- Focused Python suite: `tests/test_colab_browser_smoke.py` passed, 37 tests in 0.18s (runner elapsed 0.98s).
- Targeted browser check: passed, exit code 0, 9.84s.
- Coverage: Market Data pending-job submission blocking and resumed status check; synthetic CSV upload contract, caller-supplied provenance, no inferred rights attestation, persisted bars, and quality; operator-review caveat; and single-column Market Data controls at 390px and 320px.
- Manifest: `/content/quantlab-verification-74c32f37c61f86593c081a126563bc75399a6c24-20261017T133440Z-b725f644.json`
- Log: `/content/quantlab-verification-74c32f37c61f86593c081a126563bc75399a6c24-20261017T133440Z-b725f644.log`
- Local macOS ARM64 checks at this source SHA: `pytest -q tests/test_colab_browser_smoke.py` passed 37 tests in 0.05s; `git diff --check 15bb80e90c19ed8750ce7681d05190f506576e34...74c32f37c61f86593c081a126563bc75399a6c24` passed.

This is focused verification only. The serial full Python suite with `pytest --durations=20`, Ruff, full browser smoke, deterministic synthetic historical backtest, setup in a separate clean Colab runtime, and macOS ARM64 acceptance remain pending at this source SHA.
