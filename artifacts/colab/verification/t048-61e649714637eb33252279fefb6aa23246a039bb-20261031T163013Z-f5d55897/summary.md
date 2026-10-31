# T048 focused Colab verification

- Source SHA: `61e649714637eb33252279fefb6aa23246a039bb`
- Base SHA: `13f9f75415cbbeefd49ea406c646dfdd01226c48`
- Free Colab CPU run: `20261031T163013Z-f5d55897`
- Runtime: fresh runtime; Python 3.12.10, Node 22.14.0, pnpm 11.1.2, Chromium 1243

## Results

- Clean-runtime setup: passed (1.38s)
- Change-based plan: passed (0.13s)
- Focused backtest-result retry test: passed (1 test; pytest 10.11s)
- Changed-file Ruff: failed on two E501 lines in `scripts/colab_browser_targeted.py` (lines 3979 and 3997 at this SHA); the formatting-only correction is in the local follow-up and needs checks at its new SHA.
- Static frontend build: passed (56.30s)
- Static export validation: passed (0.22s)
- Targeted Backtesting browser flow: passed (37.12s)

## Release gates

The separate clean-runtime setup gate passed at this SHA. The serial full Python suite with duration profiling, full Ruff, full browser smoke, deterministic synthetic historical backtest, and macOS ARM64 acceptance remain pending.

## Evidence archive

- Archive: `quantlab-verification-evidence-20261031T163013Z-f5d55897-2e0808b4.zip` (SHA-256 `0a7db5078803ff69c2149329c65826710808d9be026d5995e8372d4e934d87b4`)
