# Colab execution

Mac-local source editing and Git remain the source of truth. Use Colab for Linux verification, browser checks, large backtests, preprocessing, training, and compatible frontend builds. A runtime is temporary; the notebook clones the private repository again after each reset.

Before running `00_setup.ipynb`, add a Colab Secret named `QUANTLAB_GITHUB_TOKEN` containing a fine-grained, read-only token for the private repository. The setup cell reads that Secret and passes it to Git through a temporary askpass helper; it does not put the token in the remote URL, notebook, or command arguments. Do not print or save the token, and do not commit credentials or licensed market data.

The notebook pins Python 3.12.10, Node.js 22.14.0 (installed in an isolated nodeenv 1.9.1 environment), uv 0.11.14, pnpm 11.1.2, and Playwright 1.51.1. Python and frontend packages are installed from `uv.lock` and `pnpm-lock.yaml`. Run the environment setup cell first; it places the isolated Node environment on the notebook kernel PATH for later shell cells. Run the Chromium and Linux system-dependency cell next, then use the separate test, typecheck, or build cells as needed.

Mount Drive only to persist experiment outputs. Keep source changes and Git commits on the local Mac. The same `quantlab_core` package is installed by the local app and Colab. The notebook has not been verified in a fresh Colab runtime; complete that run before marking T010 complete. Current backlog status is in `TASKS.md`.
