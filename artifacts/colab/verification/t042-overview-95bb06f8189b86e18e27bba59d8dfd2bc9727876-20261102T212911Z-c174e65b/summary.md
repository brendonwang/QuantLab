# T042 Dashboard Overview — Colab verification

- Source SHA: `95bb06f8189b86e18e27bba59d8dfd2bc9727876`
- Base SHA: `d36ab0a410cf7752d334d8576f1971c45ab4230b`
- Run ID: `20261102T212911Z-c174e65b`
- Runtime: active free Colab Linux CPU; dependencies and Chromium reused.
- Scope: backend/browser-harness change tier; synthetic inputs only.

## Results

- Change-based plan: passed; backend tier selected.
- Focused regression `tests/test_colab_browser_smoke.py::ColabBrowserSmokeTests::test_targeted_dashboard_check_renders_a_persisted_completed_backtest`: passed, 1 test in 3.47s.
- Static frontend build: passed in 42.56s.
- Static export validation: passed in 0.09s.
- Targeted Overview browser flow: passed in 46.92s. It generated a synthetic completed backtest and checked the persisted run label, period, final equity, performance metrics, chart, and responsive layout.

## Evidence hashes

- Verification manifest: `74ba8273b6c8d533323ac8bb4f2bded009c0e99627dc43036a8e9400a06ab258`
- Verification log: `131dee7656d37ceffb9ba2da5c533585c4df47dc49c274b22c364956616fc1a1`
- T087 Overview manifest: `05e7b888cea1696198209ab217a8820bfe59e472156c9309b403c6f0c1d422a2`
- Colab evidence ZIP: `06ac7d1e909dfd77a9c38fbc0ec2166008bb152dc186f6b750f1cadeb39d2f45`
- ZIP path in Colab: `/content/quantlab-verification-evidence-20261102T212911Z-c174e65b-8cde5bf4.zip`
- Local ZIP transfer: pending. The Colab notebook output contains the full SHA and verification results; the archive itself has not been transferred locally.

This synthetic workflow is not evidence of market performance, provider rights, or live trading. Full Python suite/profile, Ruff, full browser smoke, deterministic synthetic historical backtest, separate clean-runtime setup, macOS ARM64 packaged/browser acceptance, and ARM64 CI remain pending. T042 stays open for Mac acceptance.
