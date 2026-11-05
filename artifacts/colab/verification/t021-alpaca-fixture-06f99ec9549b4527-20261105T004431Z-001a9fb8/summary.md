# T021 Alpaca fixture verification

- Source SHA: `06f99ec9549b4527a9c4687f9ead60b66a41f0ed`
- Run: `20261105T004431Z-001a9fb8`, fresh free Colab CPU runtime
- Evidence ZIP SHA-256: `5180da2756b8fc3a543ab5f52cee6aa2c0b32aac74a44d5ef523c0575bf79ad1`
- The ZIP index and both indexed manifest/log hashes were verified locally.

## Results

- Clean-runtime setup passed in 2.66s with Python 3.12.10, the locked uv/Node/pnpm versions, dependencies, and Chromium present.
- Focused corporate-action pytest selection passed 20 tests (232 deselected) twice; pytest reported 29.71s and 10.88s, while the run manifest recorded 32.88s and 15.92s.
- Static frontend build passed twice (65.59s, 68.87s); static export validation passed twice (0.17s, 0.16s).
- Fixture browser/API vertical passed twice (12.29s, 12.41s): no-review ingestion returned HTTP 503, the test-only queued path completed, six mocked bar calls were made, and three DuckDB plus three Parquet rows were persisted.
- The wrapper repeated the focused tests, build/export validation, and browser/API runner; both outcomes are retained in the manifest. No live Alpaca request or provider-rights claim was made.

## Pending

The full serial Python suite with `pytest --durations=20`, Ruff, full browser smoke, deterministic synthetic historical backtest, and current-SHA macOS ARM64 acceptance remain pending. T021 remains open until provider entitlement, retention, derived-artifact and Colab-processing rights, and complete corporate-action coverage are independently established.
