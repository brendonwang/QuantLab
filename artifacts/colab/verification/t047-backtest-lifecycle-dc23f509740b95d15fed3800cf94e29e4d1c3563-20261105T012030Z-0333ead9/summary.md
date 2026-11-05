# T047 Backtesting lifecycle verification

- Source SHA: `dc23f509740b95d15fed3800cf94e29e4d1c3563`
- Colab run: `20261105T012030Z-0333ead9` (free CPU, clean runtime)
- Baseline: `06f99ec9549b4527a9c4687f9ead60b66a41f0ed`; change plan classified the diff as `docs-only`.
- Passed: clean-runtime setup (Python 3.12.10, uv 0.11.14, Node 22.14.0, pnpm 11.1.2, frontend dependencies, Chromium); static build (77.41s); static-export validation (0.18s); generated-only T047/T048 lifecycle (59.27s).
- Lifecycle: 1,207 synthetic sessions; completed and failed job paths; progress and user-safe failure checks; API-restart persistence. Stored result and JSON export SHA-256 both equal `940bc01be6ed1241ebd7dcbc9de06f5088cb5d97979d2a1a3ef3866aab0215cb`.
- Evidence archive: `quantlab-verification-evidence-20261105T012030Z-0333ead9-2eca394a.zip`, SHA-256 `dd40f67d97ad8820efdb0ad6282683af2a0faa70f459ac1dacff237403e08fb4`.
- Static export archive: `quantlab-static-export-dc23f509740b95d15fed3800cf94e29e4d1c3563-20261105T012030Z-0333ead9.zip`, SHA-256 `d432b43784de96f28784dc26361d3f9a1a06eace494fb325c1d58854d4244259`; its 19 file hashes and embedded source marker were verified locally.
- Manifest SHA-256: `25a17ab07a88ff13bf17ec2b9cf9d3639373fe4f81515e76ae5136234c2fe64d`; log SHA-256: `e7a2501b2d45c40b78f526ee98697acbb064df078beb6d25d5cd28e8bb43ad07`.
- This is synthetic workflow correctness and portability evidence; it makes no provider-data or performance claim. Full Python profiling suite, Ruff, full browser smoke, deterministic historical backtest, macOS ARM64 acceptance, and ARM64 CI remain pending. `T047` remains open until current-source Mac acceptance passes.
