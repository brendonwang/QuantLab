# Alpaca fixture compatibility check on macOS ARM64

- Exact source SHA: `a62a9b1bcae382e6ed7d4847588be140a81a7d60`.
- Runtime: macOS ARM64; working tree clean before and after.
- Focused API and market-data tests: **18 passed** in 3.52s (4.35s wall), with 7 existing deprecation warnings. The command was `/usr/bin/time -p env -u TIINGO_API_TOKEN -u ALPACA_PAPER_API_KEY -u ALPACA_PAPER_SECRET_KEY -u TIINGO_RIGHTS_REVIEW_JSON -u ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON ./.venv/bin/pytest -q apps/api/tests/test_api.py::ApiTest::test_queued_alpaca_ingestion_persists_provider_mapped_actions apps/api/tests/test_api.py::ApiTest::test_queued_alpaca_ingestion_reconciles_the_full_requested_range apps/api/tests/test_api.py::ApiTest::test_queued_alpaca_invalid_action_preserves_existing_snapshot tests/test_quantlab_core_market_data.py`.
- `./.venv/bin/python scripts/verify_macos_arm64.py`: **passed** in 7.54s (10.1s wall). The report covers optimizer and model load/inference, shared-core imports, SQLite, DuckDB/Parquet, API startup/restart, and local paper lifecycle persistence. No provider request was used.
- The raw command output and a run manifest were not persisted; this record is based on the subagent's execution report. Ruff and compile checks were not run. This is focused fixture compatibility evidence, not full ARM64 release or browser acceptance.
