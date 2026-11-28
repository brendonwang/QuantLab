import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "colab_notebook_source.py"


def load_verifier():
    spec = importlib.util.spec_from_file_location("colab_notebook_source", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.verify_notebook_source


class NotebookSourceVerificationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.checkout = Path(self.temporary.name)
        self._git("init", "-q")
        self._git("config", "user.name", "QuantLab test")
        self._git("config", "user.email", "quantlab-test@example.invalid")
        notebook = {
            "metadata": {"colab": {"name": "00_setup.ipynb"}},
            "cells": [
                {"cell_type": "markdown", "source": ["# setup\n"]},
                {"cell_type": "code", "source": ["print('pinned')\n"]},
            ]
        }
        path = self.checkout / "colab" / "00_setup.ipynb"
        path.parent.mkdir()
        path.write_text(json.dumps(notebook), encoding="utf-8")
        self._git("add", "colab/00_setup.ipynb")
        self._git("commit", "-qm", "pinned notebook")
        self.source_sha = self._git("rev-parse", "HEAD")
        # A stale worktree copy must not be used in place of the pinned blob.
        path.write_text(json.dumps({"cells": []}), encoding="utf-8")

    def tearDown(self):
        self.temporary.cleanup()

    def _git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.checkout), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def _colab_modules(self, active, executing):
        google = ModuleType("google")
        colab = ModuleType("google.colab")
        colab._message = SimpleNamespace(
            blocking_request=lambda *args, **kwargs: {"ipynb": active}
        )
        google.colab = colab
        ipython = ModuleType("IPython")
        ipython.get_ipython = lambda: SimpleNamespace(
            kernel=SimpleNamespace(get_parent=lambda: {"content": {"code": executing}})
        )
        return {"google": google, "google.colab": colab, "IPython": ipython}

    def test_uses_pinned_blob_and_emits_file_and_code_digests(self):
        verify = load_verifier()
        source = "print('pinned')"
        active = {
            "metadata": {"colab": {"name": "00_setup.ipynb"}},
            "cells": [{"cell_type": "code", "source": source}],
        }
        with patch.dict(sys.modules, self._colab_modules(active, source)):
            identity = verify(self.checkout, self.source_sha, also_executed=(source,))

        pinned = subprocess.check_output(
            ["git", "show", f"{self.source_sha}:colab/00_setup.ipynb"], cwd=self.checkout
        )
        self.assertEqual(identity["source_sha"], self.source_sha)
        self.assertEqual(identity["path"], "colab/00_setup.ipynb")
        self.assertEqual(identity["git_file_sha256"], hashlib.sha256(pinned).hexdigest())
        self.assertEqual(
            identity["code_cells_sha256"],
            hashlib.sha256(json.dumps([source], separators=(",", ":")).encode()).hexdigest(),
        )
        active["metadata"]["colab"]["name"] = "Copy of 00_setup.ipynb"
        with patch.dict(sys.modules, self._colab_modules(active, source)):
            self.assertEqual(verify(self.checkout, self.source_sha)["path"], "colab/00_setup.ipynb")

    def test_rejects_invalid_sha_and_active_or_executed_mismatches(self):
        verify = load_verifier()
        with patch.object(subprocess, "check_output") as show:
            with self.assertRaisesRegex(ValueError, "full lowercase"):
                verify(self.checkout, "main")
            show.assert_not_called()

        source = "print('pinned')"
        cases = (
            (
                {
                    "metadata": {"colab": {"name": "00_setup.ipynb"}},
                    "cells": [{"cell_type": "code", "source": "print('stale')"}],
                },
                source,
                (),
            ),
            (
                {
                    "metadata": {"colab": {"name": "00_setup.ipynb"}},
                    "cells": [{"cell_type": "code", "source": source}],
                },
                "print('stale')",
                (),
            ),
            (
                {
                    "metadata": {"colab": {"name": "00_setup.ipynb"}},
                    "cells": [{"cell_type": "code", "source": source}],
                },
                source,
                ("print('stale')",),
            ),
        )
        for active, executing, also_executed in cases:
            with self.subTest(active=active, executing=executing, also_executed=also_executed):
                with (
                    patch.dict(sys.modules, self._colab_modules(active, executing)),
                    self.assertRaisesRegex(RuntimeError, "differs from the pinned workflow"),
                ):
                    verify(self.checkout, self.source_sha, also_executed=also_executed)

    def test_binds_a_stage_notebook_by_its_name_and_full_executable_cells(self):
        path = self.checkout / "colab" / "02_frontend.ipynb"
        notebook = {
            "metadata": {"colab": {"name": path.name}},
            "cells": [
                {"cell_type": "markdown", "source": "# Frontend\n"},
                {"cell_type": "code", "source": ["print('frontend')\n"]},
                {"cell_type": "code", "source": ["print('build')\n"]},
            ],
        }
        path.write_text(json.dumps(notebook), encoding="utf-8")
        self._git("add", "colab/02_frontend.ipynb")
        self._git("commit", "-qm", "add frontend stage notebook")
        source_sha = self._git("rev-parse", "HEAD")
        active = {
            **notebook,
            "cells": [
                {"cell_type": "markdown", "source": "# Frontend\n"},
                {"cell_type": "code", "source": "print('frontend')", "outputs": ["ignored"]},
                {"cell_type": "code", "source": "print('build')"},
            ],
        }
        executing = "print('build')"
        verify = load_verifier()
        with patch.dict(sys.modules, self._colab_modules(active, executing)):
            identity = verify(self.checkout, source_sha, also_executed=("print('frontend')",))

        pinned = subprocess.check_output(
            ["git", "show", f"{source_sha}:colab/02_frontend.ipynb"], cwd=self.checkout
        )
        self.assertEqual(identity["path"], "colab/02_frontend.ipynb")
        self.assertEqual(identity["git_file_sha256"], hashlib.sha256(pinned).hexdigest())

    def test_rejects_missing_name_and_ambiguous_pinned_notebooks(self):
        source = "print('pinned')"
        verify = load_verifier()
        wrong_name = {
            "metadata": {"colab": {"name": "01_backend.ipynb"}},
            "cells": [{"cell_type": "code", "source": source}],
        }
        with (
            patch.dict(sys.modules, self._colab_modules(wrong_name, source)),
            self.assertRaisesRegex(RuntimeError, "name or code differs"),
        ):
            verify(self.checkout, self.source_sha)

        duplicate = self.checkout / "colab" / "01_backend.ipynb"
        duplicate.write_text(
            json.dumps({"cells": [{"cell_type": "code", "source": source}]}),
            encoding="utf-8",
        )
        self._git("add", "colab/01_backend.ipynb")
        self._git("commit", "-qm", "add ambiguous notebook")
        source_sha = self._git("rev-parse", "HEAD")
        active = {
            "metadata": {"colab": {"name": "00_setup.ipynb"}},
            "cells": [{"cell_type": "code", "source": source}],
        }
        with (
            patch.dict(sys.modules, self._colab_modules(active, source)),
            self.assertRaisesRegex(RuntimeError, "Multiple pinned numbered Colab notebook"),
        ):
            verify(self.checkout, source_sha)


if __name__ == "__main__":
    unittest.main()
