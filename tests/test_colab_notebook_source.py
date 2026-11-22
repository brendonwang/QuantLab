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
        active = {"cells": [{"cell_type": "code", "source": source}]}
        with patch.dict(sys.modules, self._colab_modules(active, source)):
            identity = verify(self.checkout, self.source_sha, also_executed=(source,))

        pinned = subprocess.check_output(
            ["git", "show", f"{self.source_sha}:colab/00_setup.ipynb"], cwd=self.checkout
        )
        self.assertEqual(identity["source_sha"], self.source_sha)
        self.assertEqual(identity["git_file_sha256"], hashlib.sha256(pinned).hexdigest())
        self.assertEqual(
            identity["code_cells_sha256"],
            hashlib.sha256(json.dumps([source], separators=(",", ":")).encode()).hexdigest(),
        )

    def test_rejects_invalid_sha_and_active_or_executed_mismatches(self):
        verify = load_verifier()
        with patch.object(subprocess, "check_output") as show:
            with self.assertRaisesRegex(ValueError, "full lowercase"):
                verify(self.checkout, "main")
            show.assert_not_called()

        source = "print('pinned')"
        cases = (
            ({"cells": [{"cell_type": "code", "source": "print('stale')"}]}, source, ()),
            ({"cells": [{"cell_type": "code", "source": source}]}, "print('stale')", ()),
            ({"cells": [{"cell_type": "code", "source": source}]}, source, ("print('stale')",)),
        )
        for active, executing, also_executed in cases:
            with self.subTest(active=active, executing=executing, also_executed=also_executed):
                with (
                    patch.dict(sys.modules, self._colab_modules(active, executing)),
                    self.assertRaisesRegex(RuntimeError, "differs from the pinned workflow"),
                ):
                    verify(self.checkout, self.source_sha, also_executed=also_executed)


if __name__ == "__main__":
    unittest.main()
