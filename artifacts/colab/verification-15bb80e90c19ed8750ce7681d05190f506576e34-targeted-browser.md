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

The first harness selector correction was tested at `7756750a383e2f9a723ed08aa53687d044816cac`; see [its Colab verification note](verification-7756750a383e2f9a723ed08aa53687d044816cac-targeted-browser.md). That retry passed the pending-job flow but exposed another harness-only exact-text mismatch in the CSV import confirmation. The follow-up at `74c32f37c61f86593c081a126563bc75399a6c24` changes the confirmation to a required text-prefix match; its focused local suite passed and the Colab rerun remains pending. The serial full Python suite with `pytest --durations=20`, Ruff, full browser smoke, deterministic synthetic historical backtest, setup in a separate clean Colab runtime, and macOS ARM64 acceptance remain pending.
