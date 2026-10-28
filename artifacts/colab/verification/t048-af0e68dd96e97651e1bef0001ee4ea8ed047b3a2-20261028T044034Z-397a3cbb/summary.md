# T048 focused Colab verification

- Source SHA: `af0e68dd96e97651e1bef0001ee4ea8ed047b3a2`
- Base SHA: `0d371c688bfa6d85f341ac852b275c157f4f4ba3`
- Run ID: `20261028T044034Z-397a3cbb`
- Runtime: free Google Colab CPU; dependencies and Chromium were reused.
- Evidence ZIP SHA-256: `5af1c3f2f442c63dda3429e38a4e5e81014ff64205695a083faba1c1555d7195`

## Checks

- `change-based-plan`: **passed**, 0.20s
- `focused-frontend-settings-dashboard-unit-tests`: **passed**, 0.49s
- `focused-frontend-unit-tests`: **passed**, 0.25s
- `frontend-typecheck`: **passed**, 15.97s
- `frontend-static-build`: **passed**, 61.65s
- `frontend-static-export-validation`: **passed**, 0.11s
- `targeted-browser-backtesting`: **passed**, 29.13s
- `focused-settings-optimizer-notebook-harness`: **passed**, 17.41s
- `focused-python-tests`: **passed**, 3.70s

## Release gates

- `serial full Python suite with pytest --durations=20`: **pending**
- `Ruff`: **pending**
- `full browser smoke`: **pending**
- `deterministic synthetic historical backtest`: **pending**
- `setup in a separate clean Colab runtime`: **pending**
- `macOS ARM64 acceptance`: **pending**

The focused checks do not replace the pending release gates or macOS ARM64 acceptance.
