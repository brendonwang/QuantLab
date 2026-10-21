# QuantLab synthetic Ridge macOS acceptance

- **Tested source SHA:** `d76b2852602a23ef23498dd093d408a7c549e8e3`
- **Platform:** macOS ARM64, Python 3.12.9, pinned `uv 0.11.14`
- **Colab source:** free active Linux runtime, run `20261021T023325Z-3e8b47f3`
- **Scope:** synthetic portability evidence only. No provider data, provider-backed training-result import, performance claim, or live/paper broker request.

## Colab artifacts

The shared `quantlab_core` Ridge training/export check passed in 7.28s. The smoke receipt declares `synthetic_only=true`, `performance_claim=false`, and training-result import not attempted because provider rights remain unresolved.

- Ridge bundle SHA-256: `04f33efd53433c2a816c800cedf8612e95f82748c1708c2e7b2e88177550245f`
- Synthetic fixture manifest SHA-256: `d67f361b2790436088c0c778d5180d1129713d5e3a94c05f6f5e597db5cd6357`
- Ridge ZIP: `~/Downloads/quantlab-ridge-smoke-d76b2852602a23ef23498dd093d408a7c549e8e3-85a7e60baaca.zip`
- Ridge ZIP SHA-256: `4638586cc7a6a3a8fcd5dbf9cced2b77c48547167499f4cf2921416289b68494`
- Static export ZIP: `~/Downloads/quantlab-static-export-20261021T031604Z-74f7a067.zip`
- Static export ZIP SHA-256: `94e2bd928cd1a3ef64802fdf2957d4e510cde29a8063ebbf8e7ddadd682197db`
- Static export manifest SHA-256: `1910b4de0c2ef23f259e9f3b71335afd114fbc094950d185d2d6cdd82336925c`
- Manifest source content SHA-256: `23660bf19dd5b943071139174e13e8e330e43a0d53353e0022e7be86c8b161f2` (19 files)

Both Colab archives and the static receipt were downloaded and their hashes rechecked on the Mac. The static export validator accepted the receipt for the same source SHA. No Google Drive authorization was granted.

## Packaged application acceptance

`scripts/verify_macos_release.sh` passed from a clean detached checkout at the exact tested SHA, using the verified Colab static export and Ridge bundle in isolated temporary HOME and data roots. The package was built twice and the archives matched. The release manifest, packaged static export, and pinned ARM64 `uv` were validated; the installed app started, served the exported homepage, persisted a SQLite strategy through restart, and shut down through both CLI and app launchers.

The packaged-model checks passed before and after app restart. The Ridge bundle imported, registered, and activated; forecast-only inference returned finite `QLSMOKE_RETURN_5D=0.001473771885` on both runs, with zero orders and no portfolio targets. App/model logs identify the app source SHA and bundle SHA above. The release script reported success. Its total elapsed time was not retained in the command log.

## Separate ARM64 and paper-lifecycle check

After an offline, locked production dependency sync (`uv sync --locked --offline --no-dev`, 0.47s), `scripts/verify_macos_arm64.py` passed in 7.62s on synthetic temporary data. It checked optimizer and model loading/inference, shared-core imports, SQLite, DuckDB/Parquet, API startup, storage persistence, restart and shutdown, and the simulated paper lifecycle. The lifecycle rejected orders while emergency-stopped across restart, then accepted and filled a next-session order at the synthetic open and persisted the resulting position and account state. No provider or broker request was made.

The optional `--model-bundle` path of this separate verifier was also attempted but returned HTTP 409 when its pre-seeded SPY fixture conflicted with the synthetic demo endpoint's generated SPY bars. That combined path is not counted as passing. The release acceptance above independently passed model import, registration, activation, inference, and restart using the same bundle and exact source SHA.

## Remaining gates

Full Python suite with duration profile, full Ruff, full browser smoke, deterministic synthetic historical backtest, clean-runtime setup, and provider-rights review remain open. The packaged app check is not the full browser walkthrough. Training-result import remains rights-gated; no profitability or performance claim is made.
