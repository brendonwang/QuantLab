# Colab execution

Mac-local source editing and Git remain the source-of-truth workflow. Use Colab for substantial compute: model training/tuning, large backtests, dataset preprocessing, expensive tests, Linux integration/browser tests, and compatible frontend builds. Do not rely on a runtime surviving reset.

Open `00_setup.ipynb` in Colab after syncing the private repository. Add a Colab Secret named `QUANTLAB_GITHUB_TOKEN` with repository read access, or provide a short-lived token through the notebook's hidden prompt. The notebook never writes the token into the Git remote URL or notebook source. Do not commit credentials or market data.

Persist experiment outputs outside the runtime (Google Drive or a versioned release artifact). Keep source changes and Git commits on the local Mac. The same `quantlab_core` package is installed by the local app and Colab.

The notebook is an entrypoint, not the application. Run heavy jobs only after their deterministic tests and specifications are implemented; current backlog status is in `TASKS.md`.
