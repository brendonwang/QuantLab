# T048 focused Colab verification

- Source SHA: `f04d73663b6b7fee913bd5fbbd6fdcacc4c41e15`
- Base SHA: `af0e68dd96e97651e1bef0001ee4ea8ed047b3a2`
- Run ID: `20261028T045622Z-e3584210`
- Runtime: free Google Colab CPU; dependencies and Chromium were reused.
- Manifest SHA-256: `c2f017f41e678254116383b2cc21ff39c92f05ec30131aacc6ea904359dbd7bb`
- Evidence ZIP SHA-256: `9bbb1bcae59797e0d7ac86c4ccf4f9389deb0aa0df83ad69469f2c4a17b63907`

## Checks

- `change-based-plan`: **passed**, 0.11s
- `focused-frontend-settings-dashboard-unit-tests`: **passed**, 0.31s
- `focused-frontend-unit-tests`: **passed**, 0.17s
- `frontend-typecheck`: **passed**, 15.35s
- `frontend-static-build`: **passed**, 62.97s
- `frontend-static-export-validation`: **passed**, 0.10s
- `targeted-browser-backtesting`: **failed**, 13.23s. The retry-button assertion ran after a synchronous Playwright route callback's 0.4-second sleep, which blocked the browser driver until the 503 response had restored the error UI. The failed assertion did not establish a product regression; the next commit makes the response hold deterministic in the page's fetch wrapper.
- `focused-settings-optimizer-notebook-harness`: **passed**, 16.29s
- `focused-python-tests`: **passed**, 3.98s

## Release gates

- `serial full Python suite with pytest --durations=20`: **pending**
- `Ruff`: **pending**
- `full browser smoke`: **pending**
- `deterministic synthetic historical backtest`: **pending**
- `setup in a separate clean Colab runtime`: **pending**
- `macOS ARM64 acceptance`: **pending**

Skipped release checks remain pending; this focused run is not release acceptance.
