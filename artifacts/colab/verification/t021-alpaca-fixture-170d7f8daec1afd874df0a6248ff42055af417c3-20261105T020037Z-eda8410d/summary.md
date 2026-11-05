# T021 Alpaca fixture verification

- **Source SHA:** `170d7f8daec1afd874df0a6248ff42055af417c3`; base SHA `a95cca33facfa6fb827a9ce4ad47f2ba5be4f24b`.
- **Environment:** free Colab CPU, reused active runtime; run `20261105T020037Z-eda8410d`.
- **Change plan:** passed and selected docs/backend checks. The first attempt at base SHA `a95cca33facfa6fb827a9ce4ad47f2ba5be4f24b` used a pytest node selector that matched no tests (exit 4); the selector was corrected and the exact-170 run passed.
- **Static export:** passed validation at SHA 170. Its 19 exported files were built at `a95cca33facfa6fb827a9ce4ad47f2ba5be4f24b`; frontend inputs did not change through SHA 170, and the source marker was updated and verified for SHA 170.
- **Focused consumer tests:** 3 passed in 5.49s, including the unverified corporate-action ledger rejection and verified-action-window liquidity requirement.
- **Targeted browser/API fixture:** passed in 13.22s. No-review ingestion returned HTTP 503; the test-only queued path completed; six mocked bar/action requests wrote three DuckDB and three Parquet rows. Snapshot SHA-256: `657aa7aad64194dbf7d12862c1cd60bbb28f79ae5dd6c6ac18ff5dbdf5e926d`.
- **Data boundary:** no provider credentials, live provider request, retained provider data, or rights-review variables were used. This is fixture workflow evidence only and makes no provider-rights or performance claim.
- **Evidence archive:** [Colab verification ZIP](quantlab-verification-evidence-20261105T020037Z-eda8410d-7b521e61.zip), SHA-256 `10b5aca4fc0399d7d4c15aad35f411851b66f35bdae57e39f458f4b876a0dbbd`. Embedded manifest SHA-256 `61261956dd8fd5786a980b73f80550fe7a43ed21238bf3acd00aed4c3fd7d5f5`; log SHA-256 `447b57eb1a06d7ac217a9168509111ef01ad66370e84c6a290bad99c25db392b`.
- **Static export archive:** [19-file export ZIP](quantlab-static-export-170d7f8daec1afd874df0a6248ff42055af417c3-20261105T020037Z-eda8410d.zip), SHA-256 `07c1bd4a1c2d846ee37312ef4d75c0bf6e1db9ba619f2eb72679750e10814128`.
- **Export index:** [index.json](index.json) binds the per-file hashes, run ID, source SHA, and original build SHA.
- **Still pending at this SHA:** full serial Python suite/profile with `pytest --durations=20`, Ruff, full browser smoke, deterministic synthetic historical backtest, separate clean-runtime setup, and ARM64 CI. T021 remains open pending rights review for retention, derived artifacts, and Colab processing.
