import json
import unittest
from pathlib import Path

NOTEBOOK = Path(__file__).resolve().parents[1] / "colab" / "00_setup.ipynb"


class ColabNotebookSetupTests(unittest.TestCase):
    def test_locked_workspace_is_installed_into_notebook_kernel(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = notebook["cells"]
        setup_index = next(
            index
            for index, cell in enumerate(cells)
            if "!uv sync --locked --all-packages --all-groups --python 3.12.10"
            in "".join(cell.get("source", []))
        )
        setup = "".join(cells[setup_index]["source"])

        cd_index = next(
            index
            for index, cell in enumerate(cells)
            if "%cd /content/QuantLab" in "".join(cell.get("source", []))
        )
        export = (
            "!uv export --locked --all-packages --all-groups --no-emit-workspace "
            "--format requirements-txt"
        )
        install = "%pip -q install -r /content/QuantLab/.colab-kernel-requirements.txt"
        normalized_setup = setup.replace(" \\\n    ", " ")
        self.assertIn("!uv sync --locked --all-packages --all-groups --python 3.12.10", setup)
        self.assertLess(cd_index, setup_index)
        self.assertLess(normalized_setup.index(export), normalized_setup.index(install))
        self.assertIn("--output-file /content/QuantLab/.colab-kernel-requirements.txt", setup)
        self.assertIn(">/dev/null", setup)
        self.assertIn(
            "%pip -q install --no-deps -e /content/QuantLab/packages/quantlab_core",
            setup,
        )
        self.assertIn(
            'sys.path.insert(0, "/content/QuantLab/packages/quantlab_core/src")',
            setup,
        )
        self.assertTrue(
            any(
                "from quantlab_core import" in "".join(cell.get("source", []))
                for cell in cells[setup_index + 1 :]
            )
        )

    def test_synthetic_backtest_cell_resolves_shared_core_from_synced_checkout(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        backtest = next(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if '"format": "quantlab-synthetic-backtest-v1"'
            in "".join(cell.get("source", []))
        )

        source_path = (
            'sys.path.insert(0, str(Path("/content/QuantLab/packages/quantlab_core/src")))'
        )
        self.assertIn("import sys", backtest)
        self.assertLess(backtest.index(source_path), backtest.index("from quantlab_core import"))

    def test_colab_toolchains_and_browser_install_remain_pinned(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
        setup = next(cell for cell in cells if "uv sync --locked" in cell)
        browser = next(cell for cell in cells if "playwright install --with-deps" in cell)

        for requirement in (
            "%pip -q install uv==0.11.14",
            "uv python install 3.12.10",
            "--python 3.12.10",
            "nodeenv==1.9.1 nodeenv --node=22.14.0",
            "pnpm@11.1.2",
            'subprocess.run(["pnpm", "install", "--frozen-lockfile"], check=True)',
        ):
            self.assertIn(requirement, setup)
        self.assertIn("playwright==1.63.0", browser)
        self.assertIn("install --with-deps chromium", browser)
        self.assertLess(cells.index(setup), cells.index(browser))

    def test_private_source_sync_keeps_secret_out_of_git_diagnostics(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        sync = "".join(notebook["cells"][1].get("source", []))

        self.assertIn('f"https://github.com/{REPO}.git"', sync)
        self.assertIn('"GITHUB_TOKEN": token', sync)
        self.assertIn('"GIT_ASKPASS": str(askpass)', sync)
        self.assertIn("capture_output=True", sync)
        self.assertIn("diagnostics were suppressed", sync)
        self.assertIn("askpass.unlink(missing_ok=True)", sync)
        self.assertIn('env.pop("GITHUB_TOKEN", None)', sync)
        git_runner = sync.split("def run_git_safely(", 1)[1].split(
            "require_fresh_destination(DEST)", 1
        )[0]
        self.assertIn(
            "subprocess.run(\n            args,\n            env=env if authenticated else None,",
            git_runner,
        )
        self.assertIn('"https://github.com/{REPO}.git"', sync)
        self.assertNotIn("token", git_runner)

    def test_source_sync_clears_stale_revision_before_any_failure(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        sync = "".join(notebook["cells"][1].get("source", []))

        clear_revision = 'globals().pop("SOURCE_REVISION", None)'
        clear_environment = 'os.environ.pop("QUANTLAB_SOURCE_REVISION", None)'
        self.assertLess(sync.index(clear_revision), sync.index("token = None"))
        self.assertLess(sync.index(clear_environment), sync.index("userdata.get("))
        self.assertLess(sync.index(clear_revision), sync.index("DEST = Path("))

    def test_persistence_cell_rejects_symlinks_and_existing_outputs(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        persist = next(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if "def persist_artifact(source):" in "".join(cell.get("source", []))
        )

        self.assertIn("reject_symlinks(source)", persist)
        self.assertIn("os.O_NOFOLLOW", persist)
        self.assertIn("os.O_NONBLOCK", persist)
        self.assertIn("os.fstat(source_file.fileno())", persist)
        self.assertIn("stat.S_ISREG(opened_stat.st_mode)", persist)
        self.assertIn('getattr(libc, "renameat2", None)', persist)
        self.assertIn("ctypes.c_uint", persist)
        self.assertIn("rename_without_overwrite(staged, destination)", persist)
        self.assertNotIn("staged.rename(destination)", persist)
        self.assertIn("create_collision_before_publish", persist)
        self.assertIn("os.mkfifo(fifo)", persist)

    def test_training_bundle_records_the_synced_source_revision(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        training = next(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if "result_json = run_training_job(" in "".join(cell.get("source", []))
        )

        self.assertIn("source_revision=SOURCE_REVISION", training)
        self.assertIn('model_metadata.get("source_revision") != SOURCE_REVISION', training)
        self.assertIn('"source-revision.txt"', training)


if __name__ == "__main__":
    unittest.main()
