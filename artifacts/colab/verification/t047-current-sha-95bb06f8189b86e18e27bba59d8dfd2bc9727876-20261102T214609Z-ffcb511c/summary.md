# T047 current-SHA Colab diagnostic

- Source SHA: `95bb06f8189b86e18e27bba59d8dfd2bc9727876`
- Run ID: `20261102T214609Z-ffcb511c`
- Runtime: active free Colab Linux runtime; existing dependencies and Chromium reused
- Change plan: passed in 0.17s; selected docs and backend checks
- Focused Python tests: **failed** (exit 1, 9.03s); pytest reported 1 failed and 95 passed in 7.48s
- Failure: `tests/test_colab_browser_smoke.py::ColabBrowserSmokeTests::test_targeted_backtest_check_covers_measurable_session_progress` expected the literal `page.route("**/api/backtests/1/result", mock_result)`; the current targeted browser harness registers `page.route("**/api/backtests/*/result", mock_result)`. This is a stale source-contract assertion; no product defect was indicated.
- The runner stopped at the failed focused suite. Typecheck, static build/export, synthetic lifecycle, and targeted Overview/Backtesting browser checks were not run in this run.
- Full Python suite/profile, Ruff, full browser smoke, deterministic historical backtest, clean-runtime setup, and macOS ARM64 acceptance remain **pending**.

Evidence:

- Manifest SHA-256: `8daa64f1b90a9dbfece66ce25db6fb14217416bccc6bdc2577463085ece0a802`
- Log SHA-256: `bcd47a37c8c28052903b6871490ead111183b072f4364de6eb89394795990ebd`
- ZIP: [quantlab-verification-evidence-20261102T214609Z-ffcb511c-6778ced0.zip](quantlab-verification-evidence-20261102T214609Z-ffcb511c-6778ced0.zip)
- ZIP SHA-256: `de8accc9e63b8ee69ad441ca68397e659cc67a93619fb351ec46df4c852052be`
