# QuantLab synthetic Ridge and fixture acceptance

- **Tested source SHA:** `72ea65e6544ab4bdede46b8125185d931c3da6b2`
- **Platforms:** free Colab Linux CPU and macOS ARM64
- **Scope:** deterministic synthetic model portability plus mocked Alpaca fixture ingestion. No provider data, live/paper orders, or performance claim.

## Colab checks

The shared-core Ridge training/export check passed in 7.02s. The frontend static build passed in 58.1s and export validation in 0.11s. The targeted Research / Models browser flow passed in 40.61s; it registered and explicitly activated the synthetic bundle, checked forecast parity with `quantlab_core`, and verified unchanged registry and inference after page reload and API restart. The separate Alpaca fixture-only browser/API flow passed in 8.74s: it made four mocked fixture calls, wrote three rows to both DuckDB and Parquet, and confirmed unauthenticated/unreviewed ingestion is gated with HTTP 503.

- Ridge model bundle SHA-256: `94b3ec90bd2caf3e1109cda728d295d96681932659c284a2c123424d10b97b76`
- Training-result SHA-256 (not imported): `c3aa062371f94683ace8050be98dcf034c9b06f2cfa36e857ad8a3b197e217d0`
- Synthetic fixture-manifest SHA-256: `d67f361b2790436088c0c778d5180d1129713d5e3a94c05f6f5e597db5cd6357`
- Ridge smoke ZIP: `artifacts/colab/verification/quantlab-ridge-smoke-72ea65e6544ab4bdede46b8125185d931c3da6b2-170f3d51d215.zip`
- Ridge smoke ZIP SHA-256: `4d4a8f29304a8f9385962eeb854d8e831259a69d72f1f8b58c77ef91451f2602`
- Static export ZIP SHA-256: `f54c03647e2facb4c793cbfa780a0580fbee18e8c64844a8ea7d2228ccc5e9a9`
- Static export content SHA-256: `7e6754518ea0242d68e13dc5f156f935b32f32130c02efa93419c1f787294ad8` (19 files)
- Static export receipt SHA-256: `d26cd23652538416adb7d90f527e7dbec777ddb93d44b604a1d70b997fb219c9`
- Verification evidence ZIP SHA-256: `f0a2f5e686720865d1b9183710dbe6ebedaf39aed5cd0777ecfd42d82ad3277a`

The [Colab evidence ZIP](../../colab/verification/quantlab-verification-evidence-20261021T043110Z-96562a2f.zip) contains the exact-SHA manifest and log plus prior per-SHA records. Its CRC, embedded source SHA, and per-file hashes were checked on the Mac. The manifest keeps the full Python suite/profile, Ruff, full browser smoke, synthetic historical backtest, clean-runtime setup, and Colab-recorded macOS gate marked pending; the local packaged Mac result below is reported separately.

## Packaged macOS ARM64 acceptance

`scripts/import_colab_static_export.py` accepted the export receipt and staged the same-SHA assets. `scripts/verify_macos_release.sh` passed with `QUANTLAB_REQUIRE_STATIC_EXPORT=1` and the same-SHA model bundle, using isolated temporary HOME and application data. The package was built twice with identical output; the release manifest and static export validated; 55 locked dependencies installed offline from the existing uv cache; the app served the exported homepage, persisted a SQLite strategy across restart, and shut down through both launchers. The packaged model verifier imported, registered, and activated Ridge through the running API. Forecast-only inference returned the same finite value before and after restart (`QLSMOKE_RETURN_5D=0.001473771885`), with zero orders and no portfolio targets.

The first sandboxed attempt stopped before installation because its inherited uv-cache path was inaccessible. An isolated-cache retry could not reach Python package downloads because outbound DNS was unavailable. The successful run used the pre-existing local uv cache in offline mode; the app, package, and database remained under the script's temporary test roots.

## Remaining acceptance

The packaged Mac Research / Models Chrome walkthrough, full serial suite/profile, full Ruff, full browser smoke, deterministic synthetic historical backtest, separate clean-runtime setup, and remaining full-release acceptance are not established by this record. The Alpaca fixture run uses mocked responses and does not attest to provider entitlements, local retention rights, derived-artifact rights, or Colab-processing rights. Training-result import remains rights-gated.
