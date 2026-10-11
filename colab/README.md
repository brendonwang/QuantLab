# Colab execution

## Reproducible model training

Training runs use the same `quantlab_core` package as the local app. They consume a `quantlab-training-job-v1` JSON bundle, a separate dataset manifest, `bars.parquet`, and `eligibility.parquet`. The job fixes the supported feature/target schema, strategy, provider, XNYS train/validation dates, six-session label purge, development period, and untouched holdout. Validation labels must finish before the holdout starts.

The data directory must contain two regular files with fixed names. `bars.parquet` uses the `DailyOHLCV` columns and includes provider/license metadata; `eligibility.parquet` has exactly one row per bar session with a `session` Date and `symbols` List(String) column. The symbols list is the point-in-time eligible universe for that session. The runner checks provider consistency, duplicate/missing eligibility sessions, XNYS history, and the input hashes. It refuses bars on or after the holdout start, trains only on the declared training rows, computes validation MSE, and exports a checksummed model bundle with validation prediction references and a result JSON. It never exports raw bars or holdout metrics.

Prepare data and review rights on the Mac. Use `make_training_dataset_manifest` to hash `bars.parquet` and `eligibility.parquet`; its manifest records the provider, active provider plan, eligibility source, HTTPS terms URL, review date, and explicit permissions for durable source-data and derived-model storage. Put that manifest SHA-256 in the training job's `dataset.manifest_sha256`, then serialize the job with `make_training_job_bundle`. The rights fields are a human attestation; QuantLab cannot verify the provider plan or the point-in-time eligibility source. Do not use Tiingo Starter or trial data for durable source or model artifacts. Keep T021 open until a compatible provider/source and plan are selected.

In Colab, upload exactly `training-job.json` and `dataset-manifest.json` in the training cell. Use the Files pane to upload the two data files into `/content/QuantLab-data/`; they remain in the temporary runtime. The training cell writes `model.qmodel`, `training-result.json`, the dataset manifest, and `source-revision.txt` into `/content/QuantLab-training-output/<job_id>/`. The latter records the full source commit SHA printed as `QUANTLAB_SOURCE_REVISION`; it does not change the model or result schemas. Persist that output directory with `persist_artifact(path)` if the rights review allows it. Never persist the raw Parquet inputs unless their exact license separately permits it.

Mac-local source editing and GitHub remain the source of truth. Use Colab for Linux verification, browser checks, large backtests, preprocessing, training, and compatible frontend builds. Each temporary runtime gets a fresh GitHub fetch or a Git bundle for the exact committed revision. Current shared-core Ridge and LightGBM training is deterministic CPU execution; use GPU only for workloads and implementations that benefit from it.

For authenticated fetch, add a Colab Secret named `QUANTLAB_GITHUB_TOKEN` containing a fine-grained, read-only token for the private repository. The setup cell passes it to Git through a temporary askpass helper; it does not put the token in the remote URL, notebook, or command arguments. Set `QUANTLAB_REF` to the branch, tag, or commit to run (default `codex/quantlab-corrected-allocation`). The sync cell fetches that ref into a detached checkout and refuses to reuse a dirty or unrelated checkout. Without a Secret, follow the Git-bundle instructions above; the bundle path requires the exact full source SHA and a file upload in the Colab browser.

If the Secret is unavailable, create a bundle on the Mac from the committed source revision and upload that single file when the setup cell prompts:

```sh
git rev-parse HEAD
git bundle create /tmp/QuantLab.bundle HEAD
```

Enter the full SHA printed by `git rev-parse HEAD`. A bundle contains committed Git objects only; uncommitted edits are not transferred. The setup cell verifies the bundle, checks out the entered SHA detached, and compares `HEAD` to that exact SHA before setting `QUANTLAB_SOURCE_REVISION`. Do not print or save the token, and do not commit credentials or licensed market data.

The notebook pins Python 3.12.10, Node.js 22.14.0 (installed in an isolated nodeenv 1.9.1 environment), uv 0.11.14, pnpm 11.1.2, and Playwright 1.51.1. Python and frontend packages are installed from `uv.lock` and `pnpm-lock.yaml`. Run the environment setup cell first; it places the isolated Node environment on the notebook kernel PATH for later shell cells. Run the Chromium and Linux system-dependency cell next, then use the separate test, typecheck, build, and training cells as needed.

Mount Drive only to persist selected experiment outputs with `persist_artifact(path)`. It refuses to overwrite an existing entry. Drive is not a source checkout; keep source changes and Git commits in the local Mac/GitHub repository. The same `quantlab_core` package is installed by the local app and Colab. The notebook has not been verified in a fresh Colab runtime; complete that run before marking T010 complete. Current backlog status is in `TASKS.md`.
