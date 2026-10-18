# Colab registered-Ridge backtest checkpoint

- Runtime: free Colab Linux CPU
- Source SHA: `9b8d3db8c048cbaa9cca4e502226e6a3872b74f3`
- Base SHA: `acb83e61e7415d8f5c9ca00b74314684729fa937`
- Run ID: `20261018T021715Z-4db601cb`
- Duration: 364.14 seconds
- Model bundle SHA-256: `8db13f415783f069ebee921a57077f08b306b01f44fc51d739d67b0ced5e0ec8`
- Synthetic input-bars SHA-256: `cea3a7ed69466895aa1b667600453ddb9baf629c7a92e2609fe46011ade8c6a4`
- Persisted backtest run ID: `e743c466ab242a0f5f5a75a26dc96f993b7ce4431af9978dcec49e606d591231`
- Backtest job ID: `3`

The change plan, exact-range diff check, 48 browser-harness tests, focused Ruff, Python syntax check, registered-model API integration test, and targeted Backtesting browser check passed. The registered Ridge flow then validated the artifact and confirmed the result, export, completed job, and run ID survived API restart. Its receipt is recorded in the embedded manifest.

The full browser-smoke command exited 1 later in the simulated paper-order lifecycle because its harness expected an API `remaining_quantity` field that `OrderSnapshot` does not provide. This run is a passed Ridge persistence checkpoint and a failed full-browser-smoke gate. It is not a complete vertical or release pass. The run used generated synthetic data only and makes no performance claim. Full suite, full Ruff, full browser smoke, synthetic historical backtest, clean-runtime setup, and macOS ARM64 release acceptance remain separate gates.

Evidence archive: [quantlab-backtest-acceptance-9b8d3db8c048cbaa9cca4e502226e6a3872b74f3-20261018T021715Z-4db601cb.zip](quantlab-backtest-acceptance-9b8d3db8c048cbaa9cca4e502226e6a3872b74f3-20261018T021715Z-4db601cb.zip)

- Archive SHA-256: `dfadca6268a6ae853db42eb26c8da985a238c209540dd6cc119e4a086cb435f7`
- Embedded manifest SHA-256: `4ed39afa2d7def96728e88abb5439a4591f24420bf5870c9d1ebf64b2ddbce43`
