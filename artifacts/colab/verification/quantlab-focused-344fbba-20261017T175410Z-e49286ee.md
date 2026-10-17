# Colab focused verification — 2026-10-17

- Source SHA: `344fbba420f57ac302019eedf1ef04e6b15edc59`
- Base SHA: `fc52720439621db3b3eef984623c9d262f69b97d`
- Runtime: free Colab CPU; existing Python, Node, pnpm, and Chromium setup reused.
- Changed paths: `TASKS.md`, `scripts/colab_browser_targeted.py`, `tests/test_colab_browser_smoke.py`.

## Results

| Check | Result | Elapsed |
|---|---|---:|
| Locked Python dependencies | Passed | 1.07 s |
| Frozen frontend dependencies | Passed | 2.55 s |
| Change-based verification plan | Passed | 0.23 s |
| Browser-harness source regression | Passed, 38 tests | 1.96 s |
| Supervised paper-session API integration | Passed, 11 tests | 27.70 s |
| Static frontend build | Passed | 58.19 s |
| Static export validation | Passed | 0.14 s |
| Targeted Paper Trading browser acceptance | Failed, exit 1 | 54.19 s |

The browser failure occurred because the harness created a synthetic strategy through the API after the React page had fetched its strategy list. The strategy picker therefore had no matching option. This exposed isolated, one-time strategy state in the Paper Trading panel; the follow-up shares the app's existing strategy state and refreshes the API-created fixture before selecting it. The failure remains a failure at this SHA. The targeted browser flow must pass at the follow-up SHA before it can count as acceptance.

## Release gates

The serial full Python suite with `pytest --durations=20`, Ruff, full browser smoke, deterministic synthetic historical backtest, setup in a separate clean Colab runtime, and macOS ARM64 acceptance remain pending. Skipped checks remain pending.

## Artifacts

- [Colab manifest](quantlab-focused-344fbba-20261017T175410Z-e49286ee.json) — SHA-256 `124a6d17356b6664247518a11b45faaec458a8b81e6c423872cc8154ee23a761`
- [Original Colab ZIP containing the manifest and raw log](quantlab-focused-344fbba-20261017T175410Z-e49286ee.zip) — SHA-256 `64484d836d2273b764d7b7fbb09311f7e596aef6c54dba667ea789017932f640`; ZIP CRC passed. Embedded log SHA-256: `1fd15c8ef494403c88ec154e73917e7109c2a9a28cd48d996369cb4c7c52f5c9`.
