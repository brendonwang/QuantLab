# T087 verification: `e5afbe51a05d90e0cbf7f010d21ff9a5b85cf970`

Free Colab x86_64 reused the active runtime's installed dependencies and Chromium. The two focused browser-smoke contract tests passed (2 passed, 95 deselected, 2.36 seconds), and changed-file Ruff passed (0.06 seconds).

The full browser smoke failed after 53.17 seconds at model-backed backtest submission. The captured response was `HTTP 422: {"detail":"strategy configuration is invalid"}`. The synthetic lifecycle helper appended parentheses to `eligibility_source`, while the existing config validator permits only alphanumeric characters, spaces, period, slash, underscore, em dash, and hyphen. The API validation was preserved; the smoke fixture label was corrected and its focused checks passed locally before commit `79b21d8949691760e97a000b8390e776c5dbd2ca`.

Full Python suite, full Ruff, synthetic historical backtest, clean-runtime setup, and macOS ARM64 acceptance remain pending at this SHA. The failed full browser gate is not passed.

Colab manifest SHA-256: `e59fed25af0e4af6db4ede34c1d90a4883abd741ed89a333aca2d90a3c458b4c`.
Colab log SHA-256: `52f12ddbc22e65dc2e01ca295824635e76e950ec1c6a589b920b3df3cd09fe20`.
Evidence archive SHA-256: `68b96b19894f65fdc5308ffac9663e4cc5d633e1682069782d22f8c19ce34855`.
