# T048 focused verification checkpoint

**Application source SHA:** `5a3fd1adfb230aa1daf4f111ccf8144480ea71bf`

**Compute:** free Colab CPU; the Chromium repair and browser retry reused the same active runtime.

## Colab

Run `20261028T191728Z-ab1f8d1a` passed the change-based plan (0.31s), focused Backtesting frontend tests (0.42s and 0.25s), `pnpm web:typecheck` (15.09s), `pnpm web:build` (61.03s), and static export validation (0.11s). Its targeted Backtesting browser attempt failed because the pinned Chromium headless-shell executable was missing; it did not reach browser assertions. The setup cell then installed Chromium and passed its headless launch check (52.923s).

Run `20261028T193140Z-edc98b75` passed the targeted Backtesting browser check (17.20s). The check confirmed the Backtesting heading and desktop/mobile navigation. The Colab source SHA remained the same for both runs.

| Artifact | SHA-256 |
| --- | --- |
| Run 1 manifest | [JSON](quantlab-verification-5a3fd1adfb230aa1daf4f111ccf8144480ea71bf-20261028T191728Z-ab1f8d1a.json), SHA-256 `cb809defd8311268e5f922b270db9aeb83bc7ed968655aa52799932bdad69f8b` |
| Run 1 log | Included in the [recovered evidence ZIP](quantlab-t048-5a3fd1adfb230aa1daf4f111ccf8144480ea71bf-20261028-evidence.zip), SHA-256 `6c8195be164ecf3a68d5d842e71bf2d26df1114c6e7f0ee0718f5f49eb3cf02d` |
| Run 2 manifest | [JSON](quantlab-verification-5a3fd1adfb230aa1daf4f111ccf8144480ea71bf-20261028T193140Z-edc98b75.json), SHA-256 `81ea8fd9c6ba3c42fb0c88d4b263f421795a3a739460395d55906bf1c44b7179` |
| Run 2 log | Included in the [recovered evidence ZIP](quantlab-t048-5a3fd1adfb230aa1daf4f111ccf8144480ea71bf-20261028-evidence.zip), SHA-256 `e456be696907ac3831e6390c98c3d9c4711bbd843ea904d61fbd8c4fe0432ec5` |
| Static export receipt | [JSON](quantlab-static-export-20261028T193730Z-2b9070d2.json), SHA-256 `34e8905dca8806a739013bbdd151f7a77877b864f191e02a3fa7a87680ac82a2` |
| Static export handoff ZIP | [ZIP](quantlab-static-export-20261028T193730Z-2b9070d2-handoff.zip), SHA-256 `84a6a26c3ce4086b74785203bf396c22f78663bfd7609d77223f2fd780c6b7c5` |

The receipt validates a 19-file static export for the same source SHA. Export content SHA-256: `86f6aa3f98d694ff8d985d43e9f3d9eafa4891343f63a6b59f4d9499ac798d7e`.

## macOS ARM64

`scripts/verify_macos_release.sh` passed deterministic packaging, offline installation of the locked runtime dependencies, static export validation, launcher startup and health, SQLite persistence and backup/restore, synthetic Ridge import/inference parity across restart, and clean shutdown. The packaged app source SHA was `5a3fd1adfb230aa1daf4f111ccf8144480ea71bf`; the imported synthetic model bundle came from source SHA `1e355441ee2f9c2c32a79dcd1dc3709234bcccbf` and has SHA-256 `41a1321b961eaf0134b9d0f56ca79949a7f0f656c067c4ce035e49c23a8df43f`. It produced a forecast-only five-session return of `0.004265231819`, with no orders or portfolio targets; this is synthetic portability evidence, not a performance claim. The successful acceptance log SHA-256 is `e01bb4c1d320f398f4a301b25d054d2eebe2885c0a0f1609da9da1fa165bc3bd`.

Chrome rendered the packaged `#backtesting` shell in one attempt, but its API connection was unavailable by the follow-up check; paused-package retries returned connection refused. In the latest retry, the watcher saw a listener before Chrome reloaded, then the browser failed and the listener was gone at the next shell check; this is not packaged Mac browser acceptance. That check and macOS ARM64 CI remain pending. Successful package logs have SHA-256 `e01bb4c1d320f398f4a301b25d054d2eebe2885c0a0f1609da9da1fa165bc3bd` and `8759dde91dc7ca69d3a848b4ec3ec80dac8a4aa2a1a285e9dc335ab9f2326331`; both used the repository-required ARM64 `uv 0.11.14`. The paused Chrome retry logs have SHA-256 `a3fbf8154aef7f7eb038218b1d84867540a9d40791b851e4a85e61a470ea08c5` and `dc3b5c1b9ae57a66c43b13e17e62c712945cfcbdd2f5091cb939bbb49cb4e200`. Earlier Mac attempts stopped before acceptance because sandboxed uv-cache access and isolated Homebrew lookup prevented setup; their logs have SHA-256 `62bd6a944e93f58e80f0ea467421fe251f42fdac9ae36eb4d988fdb37e9d3cde` and `7f1e638f38946019aa4cbc6ae65b1c17648a2947eabb11fbb77e07ebae86b894`. All these logs are included in the [recovered evidence ZIP](quantlab-t048-5a3fd1adfb230aa1daf4f111ccf8144480ea71bf-20261028-evidence.zip).

## Remaining release gates

Both Colab manifests record the serial full Python suite with `pytest --durations=20`, Ruff, full browser smoke, deterministic synthetic historical backtest, separate clean-runtime setup, and macOS ARM64 acceptance as pending at run time. The later Mac package smoke provides platform evidence, but packaged Chrome acceptance and ARM64 CI remain pending. No provider data, external orders, or market-performance claim was involved.
