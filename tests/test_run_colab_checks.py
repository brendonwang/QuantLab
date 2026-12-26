import hashlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import run_colab_checks as runner

SHA = "a" * 40


def _notebook():
    ids = {
        "acae54e37e7d407bbb7b55eff062a284",
        "clean-runtime-preflight",
        "8dd0d8092fe74a7c96281538738b07e2",
        "d2d63d9e26d14d938bf74d785b9c3410",
        runner.RECORDER,
        "clean-runtime-setup-check-code",
        runner.ADVANCE,
        *[cell_id for stage, cells in runner.STAGES.items() for cell_id in cells],
        runner.EVIDENCE,
    }
    return {
        "cells": [
            {"cell_type": "code", "id": cell_id, "source": f"# {cell_id}\n", "metadata": {}}
            for cell_id in sorted(ids)
        ],
        "metadata": {},
        "nbformat": 4,
        "nbformat_minor": 5,
    }


class _FakeColabProcess:
    def __init__(self, command, *, returncode=0, marker=True, cell_error=False):
        self.command = command
        self.returncode = returncode
        self.marker = marker
        self.cell_error = cell_error
        self.stdout = io.StringIO("mock Colab output\n")

    def __enter__(self):
        input_path = Path(self.command[self.command.index("-f") + 1])
        notebook_path = input_path.with_name("run_output.ipynb")
        notebook = json.loads(input_path.read_text(encoding="utf-8"))
        for cell in notebook["cells"]:
            cell_id = cell.get("id")
            if self.cell_error and cell_id == runner.STAGES["focused"][0]:
                cell["outputs"] = [
                    {"output_type": "error", "ename": "RuntimeError", "evalue": "failed"}
                ]
            elif cell_id == runner.STAGES["focused"][0] and self.marker:
                cell["outputs"] = [
                    {
                        "output_type": "stream",
                        "text": (
                            f"COLAB_CHECK_SOURCE_SHA={SHA} CHECK=focused "
                            "STATUS=PASSED EXIT_CODE=0\n"
                        ),
                    }
                ]
        notebook_path.write_text(json.dumps(notebook), encoding="utf-8")
        return self

    def __exit__(self, *_):
        return False

    def wait(self):
        return self.returncode


class ColabChecksTests(unittest.TestCase):
    def test_stage_cells_are_exact_and_evidence_is_last(self):
        cells, _ = runner._selected_cells(_notebook(), ["clean-setup"])

        self.assertEqual(
            [cell["id"] for cell in cells],
            [
                "acae54e37e7d407bbb7b55eff062a284",
                "clean-runtime-preflight",
                "8dd0d8092fe74a7c96281538738b07e2",
                "d2d63d9e26d14d938bf74d785b9c3410",
                runner.RECORDER,
                "clean-runtime-setup-check-code",
                runner.EVIDENCE,
            ],
        )
        self.assertTrue(all(cell["cell_type"] == "code" for cell in cells))
        self.assertTrue(
            all(cell["outputs"] == [] and cell["execution_count"] is None for cell in cells)
        )

    def test_advance_records_before_and_after_advance_then_evidence(self):
        cells, runs_setup = runner._selected_cells(_notebook(), ["advance"])

        self.assertTrue(runs_setup)
        self.assertEqual(
            [cell["id"] for cell in cells],
            [runner.RECORDER, runner.ADVANCE, f"{runner.RECORDER}-after-advance", runner.EVIDENCE],
        )

    def test_browser_cell_is_selected_only_when_browser_stage_is_explicit(self):
        focused, _ = runner._selected_cells(_notebook(), ["focused"])
        browser, _ = runner._selected_cells(_notebook(), ["browser"])

        self.assertNotIn("d84ff21375444fd3", [cell["id"] for cell in focused])
        self.assertIn("d84ff21375444fd3", [cell["id"] for cell in browser])

    def test_clean_setup_is_only_separate_stage_and_requires_attestation(self):
        invalid = (
            ["--session", "s", "--sha", SHA, "--free", "clean-setup"],
            ["--session", "s", "--sha", SHA, "--free", "--separate", "setup"],
            ["--session", "s", "--sha", SHA, "--free", "--separate", "clean-setup", "evidence"],
            ["--session", "s", "--sha", SHA, "clean-setup"],
        )
        for argv in invalid:
            with (
                self.subTest(argv=argv),
                patch("sys.stderr", io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                runner.main(argv)

    def test_advance_and_interactive_stages_require_complete_ordered_inputs(self):
        invalid = (
            ["--session", "s", "--sha", SHA, "--free", "advance"],
            ["--session", "s", "--sha", SHA, "--free", "integration"],
            ["--session", "s", "--sha", SHA, "--free", "node"],
            ["--session", "s", "--sha", SHA, "--free", "browser"],
        )
        for argv in invalid:
            with (
                self.subTest(argv=argv),
                patch.dict(os.environ, {}, clear=True),
                patch.object(runner, "_free_session") as free_session,
                patch("sys.stderr", io.StringIO()),
            ):
                with self.assertRaises(SystemExit):
                    runner.main(argv)
                free_session.assert_not_called()

    def test_free_session_guard_requires_zero_balance_and_idle_standard_cpu(self):
        good_usage = "Current balance: 0.00 compute units\n"
        good_status = "[s] Hardware: CPU, Shape: Standard, Variant: DEFAULT, Status: IDLE\n"
        with patch.object(
            runner,
            "_run",
            side_effect=[
                types.SimpleNamespace(returncode=0, stdout=good_usage),
                types.SimpleNamespace(returncode=0, stdout=good_status),
            ],
        ) as run:
            runner._free_session("s")
        self.assertEqual(run.call_args_list[0].args[0], ["colab", "--auth", "adc", "usage"])
        self.assertIn("--session", run.call_args_list[1].args[0])

        unsafe_statuses = (
            "Current balance: 1.00 compute units\n" + good_status,
            good_usage + "[s] Hardware: GPU, Shape: Standard, Variant: DEFAULT, Status: IDLE\n",
            good_usage + "[s] Hardware: CPU, Shape: Standard, Variant: DEFAULT, Status: ACTIVE\n",
        )
        for combined in unsafe_statuses:
            with (
                self.subTest(status=combined),
                patch.object(
                    runner,
                    "_run",
                    side_effect=[
                        types.SimpleNamespace(returncode=0, stdout=combined.split("[s]")[0]),
                        types.SimpleNamespace(
                            returncode=0, stdout="[s]" + combined.split("[s]")[-1]
                        ),
                    ],
                ),
                self.assertRaises(ValueError),
            ):
                runner._free_session("s")

    def test_canonical_notebook_is_read_from_requested_git_sha(self):
        raw = json.dumps(_notebook()).encode()
        with patch.object(
            runner.subprocess,
            "run",
            return_value=types.SimpleNamespace(returncode=0, stdout=raw),
        ) as run:
            notebook, digest = runner._canonical_notebook(SHA)

        self.assertEqual(notebook, _notebook())
        self.assertEqual(digest, hashlib.sha256(raw).hexdigest())
        self.assertEqual(run.call_args.args[0], ["git", "show", f"{SHA}:colab/00_setup.ipynb"])

    def test_complete_stage_requires_exact_success_markers_and_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            process = _FakeColabProcess([])

            collect_artifacts = self._artifact_collector(SHA)

            with (
                patch.object(runner, "ROOT", Path(temp)),
                patch.object(runner, "_free_session"),
                patch.object(runner, "_canonical_notebook", return_value=(_notebook(), "b" * 64)),
                patch.object(
                    runner.subprocess,
                    "Popen",
                    side_effect=lambda command, **_: (
                        setattr(process, "command", command) or process
                    ),
                ),
                patch.dict(os.environ, {"QUANTLAB_FOCUSED_PYTEST": "tests/test_x.py"}),
                patch.dict(
                    sys.modules,
                    {
                        "colab_cli_artifacts": types.SimpleNamespace(
                            collect_artifacts=collect_artifacts
                        )
                    },
                ),
                patch("sys.stdout", io.StringIO()),
                patch("sys.stderr", io.StringIO()),
            ):
                self.assertEqual(
                    runner.main(["--session", "s", "--sha", SHA, "--free", "focused"]), 0
                )
            output = next(Path(temp).rglob("run_output.ipynb"))
            selected = json.loads(output.read_text(encoding="utf-8"))["cells"]
            self.assertEqual(selected[-1]["id"], runner.EVIDENCE)
            self.assertIn(SHA, selected[0]["source"])

    def test_failed_or_partial_cell_output_returns_failure_and_retains_notebook(self):
        for process in (
            _FakeColabProcess([], returncode=1, marker=True),
            _FakeColabProcess([], marker=False),
            _FakeColabProcess([], cell_error=True),
        ):
            with (
                self.subTest(
                    returncode=process.returncode, marker=process.marker, error=process.cell_error
                ),
                tempfile.TemporaryDirectory() as temp,
            ):
                process.command = ["colab", "exec", "-f", str(Path(temp) / "placeholder.ipynb")]
                with (
                    patch.object(runner, "ROOT", Path(temp)),
                    patch.object(runner, "_free_session"),
                    patch.object(
                        runner, "_canonical_notebook", return_value=(_notebook(), "b" * 64)
                    ),
                    patch.object(
                        runner.subprocess,
                        "Popen",
                        side_effect=lambda command, **_: (
                            setattr(process, "command", command) or process
                        ),
                    ),
                    patch.dict(os.environ, {"QUANTLAB_FOCUSED_PYTEST": "tests/test_x.py"}),
                    patch.dict(
                        sys.modules,
                        {
                            "colab_cli_artifacts": types.SimpleNamespace(
                                collect_artifacts=self._artifact_collector(SHA)
                            )
                        },
                    ),
                    patch("sys.stdout", io.StringIO()),
                    patch("sys.stderr", io.StringIO()),
                ):
                    result = runner.main(["--session", "s", "--sha", SHA, "--free", "focused"])

                self.assertEqual(result, 1)
                retained = list(Path(temp).rglob("run_output.ipynb"))
                self.assertEqual(len(retained), 1)
                self.assertTrue(json.loads(retained[0].read_text(encoding="utf-8"))["cells"])

    @staticmethod
    def _artifact_collector(sha):
        def collect_artifacts(_, *, directory, **__):
            evidence = directory / f"quantlab-verification-evidence-{sha}.zip"
            evidence.write_bytes(b"mocked artifact accepted by collector")
            return [evidence]

        return collect_artifacts


if __name__ == "__main__":
    unittest.main()
