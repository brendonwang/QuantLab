import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
NOTEBOOKS = tuple(f"{index:02d}_{name}.ipynb" for index, name in enumerate(
    ("setup", "development", "frontend", "backend", "market_data", "backtesting",
     "training", "evaluation", "build_release", "verify_release")
))


def _code_cells(notebook):
    return [
        (
            cell["source"]
            if isinstance(cell["source"], str)
            else "".join(cell["source"])
        ).rstrip("\n")
        for cell in notebook["cells"]
        if cell["cell_type"] == "code"
        and (cell["source"] if isinstance(cell["source"], str) else "".join(cell["source"])).strip()
    ]


class ColabNotebookCatalogTests(unittest.TestCase):
    def test_numbered_notebooks_are_valid_pinned_stage_entrypoints(self):
        notebooks = []
        for filename in NOTEBOOKS:
            path = ROOT / "colab" / filename
            self.assertTrue(path.is_file(), filename)
            notebook = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(notebook["nbformat"], 4)
            self.assertEqual(notebook["metadata"]["colab"]["name"], filename)
            self.assertEqual(notebook["metadata"]["kernelspec"]["name"], "python3")
            code = _code_cells(notebook)
            self.assertTrue(code, filename)
            self.assertIn("run_verification_check", "\n".join(code))
            self.assertIn("SOURCE_REVISION", "\n".join(code))
            if filename != "00_setup.ipynb":
                self.assertNotIn("QUANTLAB_GITHUB_TOKEN", "\n".join(code))
            for cell in notebook["cells"]:
                if cell["cell_type"] == "code":
                    self.assertIsNone(cell["execution_count"], filename)
                    self.assertEqual(cell["outputs"], [], filename)
                    source = (
                        cell["source"]
                        if isinstance(cell["source"], str)
                        else "".join(cell["source"])
                    )
                    if source.strip():
                        compile(source, str(path), "exec")
            notebooks.append((filename, notebook, code))

        self.assertEqual(len({tuple(code) for _, _, code in notebooks}), len(NOTEBOOKS))

    def test_source_binder_records_active_path_and_both_hashes(self):
        with tempfile.TemporaryDirectory() as temporary:
            checkout = Path(temporary)
            shutil.copytree(ROOT / "colab", checkout / "colab")
            subprocess.run(["git", "init", "-q", str(checkout)], check=True)
            subprocess.run(
                ["git", "-C", str(checkout), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(checkout), "config", "user.name", "Notebook Contract"],
                check=True,
            )
            subprocess.run(["git", "-C", str(checkout), "add", "colab"], check=True)
            subprocess.run(
                ["git", "-C", str(checkout), "commit", "-q", "-m", "pin notebooks"],
                check=True,
            )
            source_sha = subprocess.check_output(
                ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True
            ).strip()
            verifier = __import__("runpy").run_path(str(ROOT / "scripts/colab_notebook_source.py"))

            for filename in NOTEBOOKS:
                notebook_path = checkout / "colab" / filename
                notebook_bytes = notebook_path.read_bytes()
                notebook = json.loads(notebook_bytes)
                code = _code_cells(notebook)[0]
                fake_message = ModuleType("google.colab._message")
                fake_message.blocking_request = (
                    lambda _name, timeout_sec=30, value=notebook: {"ipynb": value}
                )
                fake_colab = ModuleType("google.colab")
                fake_colab._message = fake_message
                fake_google = ModuleType("google")
                fake_google.colab = fake_colab
                fake_ipython = ModuleType("IPython")
                fake_ipython.get_ipython = lambda code=code: SimpleNamespace(
                    kernel=SimpleNamespace(
                        get_parent=lambda: {"content": {"code": code}}
                    )
                )
                with patch.dict(
                    "sys.modules",
                    {
                        "google": fake_google,
                        "google.colab": fake_colab,
                        "google.colab._message": fake_message,
                        "IPython": fake_ipython,
                    },
                ):
                    record = verifier["verify_notebook_source"](checkout, source_sha)

                cells_sha = hashlib.sha256(
                    json.dumps(_code_cells(notebook), separators=(",", ":")).encode("utf-8")
                ).hexdigest()
                self.assertEqual(record["path"], f"colab/{filename}")
                self.assertEqual(record["source_sha"], source_sha)
                self.assertEqual(
                    record["git_file_sha256"], hashlib.sha256(notebook_bytes).hexdigest()
                )
                self.assertEqual(record["code_cells_sha256"], cells_sha)


if __name__ == "__main__":
    unittest.main()
