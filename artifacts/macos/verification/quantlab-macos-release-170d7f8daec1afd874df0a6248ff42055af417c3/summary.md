# macOS ARM64 packaged-app acceptance

- **Source SHA:** `170d7f8daec1afd874df0a6248ff42055af417c3` on `codex/quantlab-corrected-allocation`.
- **Environment:** macOS Darwin ARM64, Python 3.12.10, uv 0.11.14.
- **Check:** `scripts/verify_macos_release.sh`, using the Colab static export and `QUANTLAB_REQUIRE_STATIC_EXPORT=0` (this slice did not import a model bundle).
- **Package reproducibility:** two package builds matched byte-for-byte; SHA-256 `56bc570513bf3d3421b5832bd164367315bcb8aa9cf07c9bcba74c07a2026e06`.
- **Install and runtime:** the isolated package installed its locked dependencies, validated the static export, started the FastAPI service, served the exact static homepage, created and persisted a strategy across restart, created and restored a backup, and passed launcher start/stop checks. The packaged app loaded in the Chrome extension at `http://127.0.0.1:8765/`; the dashboard showed API online and the persisted acceptance strategy. The service was stopped and reported `stopped` afterward.
- **Static artifact:** Colab ZIP SHA-256 `07c1bd4a1c2d846ee37312ef4d75c0bf6e1db9ba619f2eb72679750e10814128`; 19 file hashes and the source marker were validated. The web inputs were unchanged after their build at `a95cca33facfa6fb827a9ce4ad47f2ba5be4f24b`.
- **Dependency access:** initial offline attempts could not use the temporary or sandbox-inaccessible uv cache. The successful isolated run enabled package-index access for the locked dependencies; no paid infrastructure was used.
- **Log:** [macOS acceptance output](macos-acceptance.log), SHA-256 `4e2f3ca72b6343e365c0cc22121dbf321ce6101dd2ad39f6fb3b64bd311407fe`.
- **Scope limit:** this verifies the packaged app lifecycle, persistence, static serving, and browser launch in an isolated test home/data directory. It does not verify model import/inference, real provider access or rights, or the full release gates.
