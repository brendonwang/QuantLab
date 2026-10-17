# Colab targeted browser check

- Source SHA: `7d0827140aece0ea1c7223a0e8f3e3ed3a3f3f12`
- Base SHA used for the change plan: `56d74af0cf7ed9d3cb7a078603dab823ef91d673`
- Environment: existing free Colab CPU runtime; compatible dependencies and Chromium were reused.
- Check: `targeted-browser-paper-trading`
- Command: `uv run --python 3.12.10 --with playwright==1.63.0 python scripts/colab_browser_targeted.py --section paper-trading`
- Result: **failed**, exit code 1, 7.57 seconds.
- Failure: `AssertionError: Main navigation does not mark #paper-trading as current` during the initial route check.
- Diagnosis: the browser assertion selected the current navigation item before React hydration had updated it from Overview. This is a targeted-check timing issue; it does not establish a Paper Trading product failure.
- Colab manifest: `/content/quantlab-verification-7d0827140aece0ea1c7223a0e8f3e3ed3a3f3f12-20261017T133440Z-b725f644.json`
- Colab log: `/content/quantlab-verification-7d0827140aece0ea1c7223a0e8f3e3ed3a3f3f12-20261017T133440Z-b725f644.log`

The same-SHA frontend focused Node tests, web typecheck, static build, and export validation passed. All release gates in the manifest remain pending at this SHA. The browser check must be rerun against a new full source SHA after the targeted-check fix; this failure is not counted as a pass.
