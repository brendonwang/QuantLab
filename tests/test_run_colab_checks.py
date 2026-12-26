import hashlib
import io
import json
import os
import subprocess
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


TRAIN_CHECKS = {
    "f39e763a4b9142039e3a5a04f0cf7101": ("t058-validate-training",),
    "5e5fa166801a41c9963e1bf004a2aa18": (
        "t058-training-export",
        "t058-training-output-archive",
    ),
    "cc934f0d8a044bf8bb019580b4e3a2ba": ("t058-bounded-search",),
}


class _FakeColabProcess:
    def __init__(self, command, *, returncode=0, marker=True, cell_error=False, checks=None):
        self.command = command
        self.returncode = returncode
        self.marker = marker
        self.cell_error = cell_error
        self.checks = checks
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
            elif self.checks and cell_id in self.checks:
                cell["outputs"] = [
                    {
                        "output_type": "stream",
                        "text": (
                            f"COLAB_CHECK_SOURCE_SHA={SHA} CHECK={check} "
                            "STATUS=PASSED EXIT_CODE=0\n"
                        ),
                    }
                    for check in self.checks[cell_id]
                ]
        notebook_path.write_text(json.dumps(notebook), encoding="utf-8")
        return self

    def __exit__(self, *_):
        return False

    def wait(self):
        return self.returncode


class ColabChecksTests(unittest.TestCase):
    def test_selected_cells_preserve_exact_sources_from_pinned_git_notebook(self):
        source_sha = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=runner.ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        notebook, _ = runner._canonical_notebook(source_sha)
        cells, _ = runner._selected_cells(notebook, ["clean-setup"])
        pinned = {cell["id"]: cell for cell in notebook["cells"]}

        for cell in cells:
            self.assertEqual(cell["source"], pinned[cell["id"]]["source"])
            self.assertEqual(cell["cell_type"], "code")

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
            ["--session", "s", "--sha", SHA, "--free", "hpo", "comparison"],
            ["--session", "s", "--sha", SHA, "--free", "lightgbm", "comparison"],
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

    def test_training_stage_flags_reject_missing_or_wrong_stage_combinations(self):
        inputs = "/tmp/training-inputs"
        invalid = (
            ["--session", "s", "--sha", SHA, "--free", "train"],
            ["--session", "s", "--sha", SHA, "--training-inputs", inputs, "train"],
            ["--session", "s", "--sha", SHA, "--free", "--training-inputs", inputs, "search"],
            [
                "--session",
                "s",
                "--sha",
                SHA,
                "--free",
                "--training-inputs",
                inputs,
                "train",
                "focused",
            ],
            ["--session", "s", "--sha", SHA, "--free", "--training-inputs", inputs, "focused"],
            [
                "--session",
                "s",
                "--sha",
                SHA,
                "--free",
                "--training-inputs",
                inputs,
                "train",
                "search",
                "train",
            ],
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

    def test_training_input_staging_waits_for_free_and_sha_preflight(self):
        with tempfile.TemporaryDirectory() as temp:
            events = []

            def stage_training_inputs(**_):
                events.append("stage")
                return "/content/quantlab-inputs-test"

            stage = unittest.mock.Mock(side_effect=stage_training_inputs)
            process = _FakeColabProcess([], checks=TRAIN_CHECKS)
            with (
                patch.object(runner, "ROOT", Path(temp)),
                patch.object(runner, "_free_session", side_effect=lambda _: events.append("free")),
                patch.object(
                    runner, "_verify_local_head", side_effect=lambda _: events.append("head")
                ),
                patch.object(runner, "_canonical_notebook", return_value=(_notebook(), "b" * 64)),
                patch.object(runner.sys, "path", list(sys.path)),
                patch.object(runner.sys, "executable", str(Path(temp) / ".venv/bin/python")),
                patch.object(
                    runner.subprocess,
                    "Popen",
                    side_effect=lambda command, **_: (
                        events.append("exec"),
                        setattr(process, "command", command),
                        process,
                    )[-1],
                ),
                patch.dict(
                    sys.modules,
                    {"colab_training_inputs": types.SimpleNamespace(stage_training_inputs=stage)},
                ),
                patch.dict(
                    sys.modules,
                    {
                        "colab_cli_artifacts": types.SimpleNamespace(
                            collect_artifacts=self._artifact_collector(SHA, {"train", "search"})
                        )
                    },
                ),
                patch.dict(os.environ, {"ALPACA_API_KEY": "test-secret-value"}),
                patch("sys.stdout", io.StringIO()),
                patch("sys.stderr", io.StringIO()),
            ):
                result = runner.main(
                    [
                        "--session",
                        "s",
                        "--sha",
                        SHA,
                        "--free",
                        "--training-inputs",
                        str(Path(temp) / "inputs"),
                        "train",
                        "search",
                    ]
                )

            self.assertEqual(result, 0)
            self.assertEqual(events, ["free", "head", "stage", "exec"])
            stage.assert_called_once_with(
                root=Path(temp) / "inputs",
                sha=SHA,
                search=True,
                session="s",
                cli=["colab", "--auth", "adc"],
            )
            output = next(Path(temp).rglob("run_output.ipynb"))
            executed = json.loads(output.read_text(encoding="utf-8"))
            selected = executed["cells"]
            self.assertEqual(
                [cell["id"] for cell in selected[1:]],
                [
                    runner.RECORDER,
                    *runner.STAGES["train"],
                    *runner.STAGES["search"],
                    runner.EVIDENCE,
                ],
            )
            prelude = selected[0]["source"]
            serialized = output.read_text(encoding="utf-8")
            self.assertIn("_QUANTLAB_CLI_TRAINING_DIR = '/content/quantlab-inputs-test'", prelude)
            self.assertIn("Path('/content/QuantLab')", prelude)
            self.assertIn(f"_cli_head.stdout.strip() != {SHA!r}", prelude)
            self.assertNotIn(str(Path(temp) / "inputs"), serialized)
            self.assertNotIn("test-secret-value", serialized)
            self.assertNotIn(str(Path(temp) / "inputs"), process.command)

    def test_training_preflight_failure_or_free_guard_never_executes_notebook(self):
        for guard_failure in (False, True):
            with self.subTest(guard_failure=guard_failure), tempfile.TemporaryDirectory() as temp:
                events = []
                process = _FakeColabProcess([], checks=TRAIN_CHECKS)
                stage = unittest.mock.Mock(side_effect=ValueError("bad training input preflight"))

                def free(_):
                    events.append("free")
                    if guard_failure:
                        raise ValueError("free tier guard failed")

                with (
                    patch.object(runner, "ROOT", Path(temp)),
                    patch.object(runner, "_free_session", side_effect=free),
                    patch.object(
                        runner, "_verify_local_head", side_effect=lambda _: events.append("head")
                    ),
                    patch.object(
                        runner, "_canonical_notebook", return_value=(_notebook(), "b" * 64)
                    ),
                    patch.object(runner.sys, "executable", str(Path(temp) / ".venv/bin/python")),
                    patch.object(runner.sys, "path", list(sys.path)),
                    patch.object(
                        runner.subprocess,
                        "Popen",
                        side_effect=lambda command, **_: (
                            events.append("exec"),
                            setattr(process, "command", command),
                            process,
                        )[-1],
                    ) as popen,
                    patch.dict(
                        sys.modules,
                        {
                            "colab_training_inputs": types.SimpleNamespace(
                                stage_training_inputs=stage
                            )
                        },
                    ),
                    patch("sys.stdout", io.StringIO()),
                    patch("sys.stderr", io.StringIO()),
                ):
                    result = runner.main(
                        [
                            "--session",
                            "s",
                            "--sha",
                            SHA,
                            "--free",
                            "--training-inputs",
                            str(Path(temp) / "inputs"),
                            "train",
                        ]
                    )

                self.assertEqual(result, 1)
                popen.assert_not_called()
                self.assertEqual(events, ["free"] if guard_failure else ["free", "head"])
                if guard_failure:
                    stage.assert_not_called()
                else:
                    stage.assert_called_once()

    def test_training_local_sha_guard_precedes_input_staging(self):
        with tempfile.TemporaryDirectory() as temp:
            events = []
            stage = unittest.mock.Mock(return_value="/content/quantlab-inputs-test")

            def reject_head(_):
                events.append("head")
                raise ValueError("local HEAD mismatch")

            with (
                patch.object(runner, "ROOT", Path(temp)),
                patch.object(runner, "_free_session", side_effect=lambda _: events.append("free")),
                patch.object(
                    runner,
                    "_verify_local_head",
                    side_effect=reject_head,
                ),
                patch.object(runner, "_canonical_notebook", return_value=(_notebook(), "b" * 64)),
                patch.object(runner.sys, "executable", str(Path(temp) / ".venv/bin/python")),
                patch.object(runner.sys, "path", list(sys.path)),
                patch.object(runner.subprocess, "Popen") as popen,
                patch.dict(
                    sys.modules,
                    {"colab_training_inputs": types.SimpleNamespace(stage_training_inputs=stage)},
                ),
                patch("sys.stdout", io.StringIO()),
                patch("sys.stderr", io.StringIO()),
            ):
                result = runner.main(
                    [
                        "--session",
                        "s",
                        "--sha",
                        SHA,
                        "--free",
                        "--training-inputs",
                        str(Path(temp) / "inputs"),
                        "train",
                    ]
                )

            self.assertEqual(result, 1)
            self.assertEqual(events, ["free", "head"])
            stage.assert_not_called()
            popen.assert_not_called()

    def test_training_requires_all_cell_markers_and_search_archive(self):
        cases = (
            (
                "train",
                {
                    runner.STAGES["train"][0]: TRAIN_CHECKS[runner.STAGES["train"][0]],
                    runner.STAGES["train"][1]: ("t058-training-export",),
                },
                {"train"},
            ),
            ("train search", TRAIN_CHECKS, {"train"}),
        )
        for stages, checks, artifacts in cases:
            selected_stages = stages.split()
            with self.subTest(stages=stages), tempfile.TemporaryDirectory() as temp:
                process = _FakeColabProcess([], checks=checks)
                stage = unittest.mock.Mock(return_value="/content/quantlab-inputs-test")
                with (
                    patch.object(runner, "ROOT", Path(temp)),
                    patch.object(runner, "_free_session"),
                    patch.object(runner, "_verify_local_head"),
                    patch.object(
                        runner, "_canonical_notebook", return_value=(_notebook(), "b" * 64)
                    ),
                    patch.object(runner.sys, "executable", str(Path(temp) / ".venv/bin/python")),
                    patch.object(runner.sys, "path", list(sys.path)),
                    patch.object(
                        runner.subprocess,
                        "Popen",
                        side_effect=lambda command, **_: (
                            setattr(process, "command", command) or process
                        ),
                    ),
                    patch.dict(
                        sys.modules,
                        {
                            "colab_training_inputs": types.SimpleNamespace(
                                stage_training_inputs=stage
                            )
                        },
                    ),
                    patch.dict(
                        sys.modules,
                        {
                            "colab_cli_artifacts": types.SimpleNamespace(
                                collect_artifacts=self._artifact_collector(SHA, artifacts)
                            )
                        },
                    ),
                    patch("sys.stdout", io.StringIO()),
                    patch("sys.stderr", io.StringIO()),
                ):
                    result = runner.main(
                        [
                            "--session",
                            "s",
                            "--sha",
                            SHA,
                            "--free",
                            "--training-inputs",
                            str(Path(temp) / "inputs"),
                            *selected_stages,
                        ]
                    )
                self.assertEqual(result, 1)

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
    def _artifact_collector(sha, stages=()):
        def collect_artifacts(_, *, directory, **__):
            names = [f"quantlab-verification-evidence-{sha}.zip"]
            if "train" in stages:
                names.append(f"quantlab-training-output-{sha}-mock.zip")
            if "search" in stages:
                names.append(f"quantlab-training-search-{sha}-mock.zip")
            artifacts = []
            for name in names:
                artifact = directory / name
                artifact.write_bytes(b"mocked artifact accepted by collector")
                artifacts.append(artifact)
            return artifacts

        return collect_artifacts


if __name__ == "__main__":
    unittest.main()
