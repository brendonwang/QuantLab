# QuantLab static-export package acceptance

- **App/export source SHA:** `52a8d1a6781846b79d174df02dc5e767ef9a57cb`
- **Platform:** macOS 26.5.1 ARM64, Python 3.12.9, uv 0.11.14
- **Colab:** free Linux CPU runtime; static build and export validation passed
- **Export:** 19 files; ZIP SHA-256 `5f6a9ff96f635f594fdc1c1bd2d10dc20bef458d791c9a38e2ca77ada89bdf65`; content SHA-256 `f78360a85624ad8e7ec7d3919709e983180737c9673e6b90418eb60f2625c32b`
- **Receipt:** imported by `scripts/import_colab_static_export.py` and validated against archive hash, content digest, file count, and source marker.

The isolated macOS release check passed from a clean clone of the exact app SHA with `UV_OFFLINE=1`. The two package builds matched; the release manifest and static export validated; 55 locked runtime dependencies installed offline; the app served the export's homepage byte-for-byte; SQLite state survived restart and backup/restore; and the service and launchers shut down cleanly.

A synthetic-only Ridge bundle from training SHA `a3b6f88824608b226abbedace138cf26eef6aef4` imported and inferred before and after restart. Both forecasts were `0.001473771885`, with zero orders and no portfolio targets. The bundle SHA-256 is `9d2a63815401ef0b1a3259a8ff3619d5b76cee52c1054d3532293cc293c93351`. It makes no performance claim and contains no provider-backed training result.

Provider credentials were removed from the test environment. The verifier captured the installed launcher URL rather than opening Chrome. The full installed-app browser walkthrough and full release gates remain pending; T090 stays open.
