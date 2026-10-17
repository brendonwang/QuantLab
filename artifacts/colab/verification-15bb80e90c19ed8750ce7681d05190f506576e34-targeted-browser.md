# Colab Market Data verification

- Base SHA: `89c1214f5cbd1cee33de77edb96ac24b186f9ed0`
- Source SHA: `15bb80e90c19ed8750ce7681d05190f506576e34`
- Environment: existing free Colab CPU runtime; locked dependencies and Chromium were reused.
- Change plan: passed in 0.13s; selected the frontend tier only. Skipped release checks remained pending.
- Focused frontend Node suite: passed, 4 tests, 0.15s.
- Web typecheck: passed, 6.54s.
- Static build: passed, 60.43s.
- Static export validation: passed, 0.15s.
- Targeted Market Data browser check: failed, exit code 1, 37.58s.
- Failure: after the synthetic job was queued, the UI changed the disabled submit control's accessible name to `Job #93 active`. The harness still queried `Download / update` and timed out. This is a harness-selector mismatch; it does not establish a product failure.
- Manifest: `/content/quantlab-verification-15bb80e90c19ed8750ce7681d05190f506576e34-20261017T133440Z-b725f644.json`
- Log: `/content/quantlab-verification-15bb80e90c19ed8750ce7681d05190f506576e34-20261017T133440Z-b725f644.log`

The harness selector was corrected in `7756750a383e2f9a723ed08aa53687d044816cac`. Its local focused regression passed; the Colab integration and targeted browser rerun remain pending at that new source SHA. The serial full Python suite with `pytest --durations=20`, Ruff, full browser smoke, deterministic synthetic historical backtest, setup in a separate clean Colab runtime, and macOS ARM64 acceptance remain pending.
