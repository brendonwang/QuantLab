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
        export = "!uv export --locked --all-packages --all-groups --format requirements-txt"
        install = "%pip -q install -r /content/QuantLab/.colab-kernel-requirements.txt"
        self.assertIn("!uv sync --locked --all-packages --all-groups --python 3.12.10", setup)
        self.assertLess(cd_index, setup_index)
        self.assertLess(setup.index(export), setup.index(install))
        self.assertIn("--output-file /content/QuantLab/.colab-kernel-requirements.txt", setup)
        self.assertIn(">/dev/null", setup)
        self.assertTrue(
            any(
                "from quantlab_core import" in "".join(cell.get("source", []))
                for cell in cells[setup_index + 1 :]
            )
        )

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


if __name__ == "__main__":
    unittest.main()
