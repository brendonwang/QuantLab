import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "colab_notebook_source.py"


def load_verifier():
    spec = importlib.util.spec_from_file_location("colab_notebook_source", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.verify_notebook_source


def load_cli_verifier():
    spec = importlib.util.spec_from_file_location("colab_notebook_source", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.verify_cli_cell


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

    def _pinned_notebook_bytes(self):
        return subprocess.check_output(
            ["git", "show", f"{self.source_sha}:colab/00_setup.ipynb"],
            cwd=self.checkout,
        )

    def test_cli_cell_binds_the_pinned_setup_blob_and_executed_cells(self):
        verify = load_cli_verifier()
        source = "print('pinned')"
        pinned = self._pinned_notebook_bytes()
        with patch.dict(sys.modules, self._colab_modules({}, source)):
            identity = verify(
                self.checkout,
                self.source_sha,
                notebook_sha256=hashlib.sha256(pinned).hexdigest(),
                also_executed=(source,),
            )

        self.assertEqual(
            identity,
            {
                "path": "colab/00_setup.ipynb",
                "source_sha": self.source_sha,
                "notebook_name_source": "cli_pinned_cells",
                "git_file_sha256": hashlib.sha256(pinned).hexdigest(),
                "code_cells_sha256": hashlib.sha256(
                    json.dumps([source], separators=(",", ":")).encode("utf-8")
                ).hexdigest(),
            },
        )

    def test_cli_cell_rejects_invalid_sha_digest_and_execution_mismatches(self):
        verify = load_cli_verifier()
        pinned_sha256 = hashlib.sha256(self._pinned_notebook_bytes()).hexdigest()
        invalid_arguments = (
            ("main", pinned_sha256, "full lowercase"),
            (self.source_sha, "A" * 64, "full lowercase"),
            (self.source_sha, "0" * 64, "does not match"),
        )
        for source_sha, notebook_sha256, error in invalid_arguments:
            with self.subTest(source_sha=source_sha, notebook_sha256=notebook_sha256):
                with patch.dict(sys.modules, self._colab_modules({}, "print('pinned')")):
                    with self.assertRaisesRegex((ValueError, RuntimeError), error):
                        verify(
                            self.checkout,
                            source_sha,
                            notebook_sha256=notebook_sha256,
                        )

        cases = (("stale", ()), ("print('pinned')", ("stale",)))
        for executing, also_executed in cases:
            with self.subTest(executing=executing, also_executed=also_executed):
                with (
                    patch.dict(sys.modules, self._colab_modules({}, executing)),
                    self.assertRaisesRegex(RuntimeError, "differs from the pinned workflow"),
                ):
                    verify(
                        self.checkout,
                        self.source_sha,
                        notebook_sha256=pinned_sha256,
                        also_executed=also_executed,
                    )

    def test_cli_cell_does_not_consult_colab_active_notebook(self):
        verify = load_cli_verifier()
        source = "print('pinned')"
        pinned = self._pinned_notebook_bytes()
        colab = ModuleType("google.colab")
        colab._message = SimpleNamespace(blocking_request=Mock(side_effect=AssertionError))
        with (
            patch.dict(
                sys.modules,
                {**self._colab_modules({}, source), "google.colab": colab},
            ),
        ):
            identity = verify(
                self.checkout,
                self.source_sha,
                notebook_sha256=hashlib.sha256(pinned).hexdigest(),
            )
        colab._message.blocking_request.assert_not_called()
        self.assertEqual(identity["notebook_name_source"], "cli_pinned_cells")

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

    def _colab_session_modules(self, active, executing):
        modules = self._colab_modules(active, executing)
        ipykernel = ModuleType("ipykernel")
        connect = ModuleType("ipykernel.connect")
        connect.get_connection_file = lambda: "/tmp/kernel-current-123.json"
        ipykernel.connect = connect
        modules.update({"ipykernel": ipykernel, "ipykernel.connect": connect})
        return modules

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
        self.assertEqual(identity["notebook_name_source"], "colab_metadata")
        self.assertEqual(identity["git_file_sha256"], hashlib.sha256(pinned).hexdigest())
        self.assertEqual(
            identity["code_cells_sha256"],
            hashlib.sha256(json.dumps([source], separators=(",", ":")).encode()).hexdigest(),
        )
        active["metadata"]["colab"]["name"] = "Copy of 00_setup.ipynb"
        with patch.dict(sys.modules, self._colab_modules(active, source)):
            self.assertEqual(verify(self.checkout, self.source_sha)["path"], "colab/00_setup.ipynb")

    def test_missing_metadata_name_uses_the_unique_current_kernel_session(self):
        source = "print('pinned')"
        active = {
            "metadata": {"colab": {"provenance": []}},
            "cells": [{"cell_type": "code", "source": source}],
        }
        connection = Mock()
        response = connection.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps([
            {"name": "unrelated.ipynb", "kernel": {"id": "other"}},
            {"name": "00_setup.ipynb", "kernel": {"id": "current-123"}},
        ]).encode()
        with (
            patch.dict(sys.modules, self._colab_session_modules(active, source)),
            patch("socket.gethostname", return_value="runtime"),
            patch("socket.gethostbyname", return_value="172.28.0.12"),
            patch("socket.socket") as local_socket,
            patch("http.client.HTTPConnection", return_value=connection),
        ):
            identity = load_verifier()(self.checkout, self.source_sha, also_executed=(source,))
        self.assertEqual(identity["path"], "colab/00_setup.ipynb")
        self.assertEqual(identity["notebook_name_source"], "kernel_session")
        local_socket.return_value.bind.assert_called_once_with(("172.28.0.12", 0))
        local_socket.return_value.close.assert_called_once()
        connection.request.assert_called_once_with(
            "GET", "/api/sessions", headers={"Accept": "application/json"}
        )
        connection.close.assert_called_once()

    def test_missing_name_fails_closed_for_invalid_session_evidence(self):
        source = "print('pinned')"
        active = {
            "metadata": {"colab": {"provenance": []}},
            "cells": [{"cell_type": "code", "source": source}],
        }
        matching = {"name": "00_setup.ipynb", "kernel": {"id": "current-123"}}
        cases = (
            (200, [], "172.28.0.12"),
            (200, [{"name": "00_setup.ipynb", "kernel": {"id": "other"}}], "172.28.0.12"),
            (200, [matching, matching], "172.28.0.12"),
            (200, [{**matching, "name": "01_backend.ipynb"}], "172.28.0.12"),
            (200, [{**matching, "name": None}], "172.28.0.12"),
            (403, [matching], "172.28.0.12"),
            (200, [matching], "8.8.8.8"),
            (200, [matching], "169.254.169.254"),
            (200, [matching], "0.0.0.0"),
        )
        for status, sessions, host in cases:
            connection = Mock()
            response = connection.getresponse.return_value
            response.status = status
            response.read.return_value = json.dumps(sessions).encode()
            with self.subTest(status=status, sessions=sessions, host=host):
                with (
                    patch.dict(sys.modules, self._colab_session_modules(active, source)),
                    patch("socket.gethostname", return_value="runtime"),
                    patch("socket.gethostbyname", return_value=host),
                    patch("socket.socket"),
                    patch("http.client.HTTPConnection", return_value=connection) as http_connection,
                    self.assertRaises(RuntimeError),
                ):
                    load_verifier()(self.checkout, self.source_sha)
                if host != "172.28.0.12":
                    http_connection.assert_not_called()

    def test_invalid_session_payload_or_transport_failure_fails_closed(self):
        source = "print('pinned')"
        active = {
            "metadata": {"colab": {"provenance": []}},
            "cells": [{"cell_type": "code", "source": source}],
        }
        cases = (
            ("json", b"{"),
            ("shape", b"{}"),
            ("size", b" " * (1024 * 1024 + 1)),
            ("transport", b"[]"),
        )
        for case, payload in cases:
            connection = Mock()
            connection.getresponse.return_value.status = 200
            connection.getresponse.return_value.read.return_value = payload
            if case == "transport":
                connection.request.side_effect = OSError("connection failed")
            with self.subTest(case=case):
                with (
                    patch.dict(sys.modules, self._colab_session_modules(active, source)),
                    patch("socket.gethostname", return_value="runtime"),
                    patch("socket.gethostbyname", return_value="172.28.0.12"),
                    patch("socket.socket"),
                    patch("http.client.HTTPConnection", return_value=connection),
                    self.assertRaises(RuntimeError),
                ):
                    load_verifier()(self.checkout, self.source_sha)
                connection.close.assert_called_once()

    def test_session_name_does_not_bypass_current_or_recorder_cell_checks(self):
        source = "print('pinned')"
        active = {
            "metadata": {"colab": {"provenance": []}},
            "cells": [{"cell_type": "code", "source": source}],
        }
        for executing, also_executed in (("stale", ()), (source, ("stale",))):
            connection = Mock()
            connection.getresponse.return_value.status = 200
            connection.getresponse.return_value.read.return_value = json.dumps([
                {"name": "00_setup.ipynb", "kernel": {"id": "current-123"}}
            ]).encode()
            with self.subTest(executing=executing, also_executed=also_executed):
                with (
                    patch.dict(sys.modules, self._colab_session_modules(active, executing)),
                    patch("socket.gethostname", return_value="runtime"),
                    patch("socket.gethostbyname", return_value="172.28.0.12"),
                    patch("socket.socket"),
                    patch("http.client.HTTPConnection", return_value=connection),
                    self.assertRaisesRegex(RuntimeError, "name or code differs"),
                ):
                    load_verifier()(self.checkout, self.source_sha, also_executed=also_executed)

    def test_present_invalid_name_never_falls_back_to_session(self):
        source = "print('pinned')"
        for name in (None, "", "01_backend.ipynb"):
            active = {
                "metadata": {"colab": {"name": name}},
                "cells": [{"cell_type": "code", "source": source}],
            }
            with self.subTest(name=name):
                with (
                    patch.dict(sys.modules, self._colab_session_modules(active, source)),
                    patch("http.client.HTTPConnection") as connection,
                    self.assertRaises(RuntimeError),
                ):
                    load_verifier()(self.checkout, self.source_sha)
                connection.assert_not_called()

    def test_session_endpoint_must_be_on_a_local_interface(self):
        source = "print('pinned')"
        active = {
            "metadata": {"colab": {"provenance": []}},
            "cells": [{"cell_type": "code", "source": source}],
        }
        with (
            patch.dict(sys.modules, self._colab_session_modules(active, source)),
            patch("socket.gethostname", return_value="runtime"),
            patch("socket.gethostbyname", return_value="172.28.0.12"),
            patch("socket.socket") as local_socket,
            patch("http.client.HTTPConnection") as connection,
            self.assertRaises(RuntimeError),
        ):
            local_socket.return_value.bind.side_effect = OSError("not a local address")
            load_verifier()(self.checkout, self.source_sha)
        local_socket.return_value.close.assert_called_once()
        connection.assert_not_called()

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
