import ast
import hashlib
import importlib.util
import io
import json
import os
import re
import runpy
import stat
import subprocess
import sys
import tempfile
import unittest
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

NOTEBOOK = Path(__file__).resolve().parents[1] / "colab" / "00_setup.ipynb"


def notebook_cell_source(cell_id):
    notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
    return "".join(
        "".join(cell.get("source", []))
        for cell in notebook["cells"]
        if cell.get("id") == cell_id
    )


def load_notebook_functions(source, names, namespace):
    tree = ast.parse(source)
    functions = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in names
    ]
    missing = set(names) - {function.name for function in functions}
    if missing:
        raise AssertionError(f"Notebook functions not found: {sorted(missing)}")
    module = ast.Module(body=functions, type_ignores=[])
    exec(compile(module, "<notebook helper harness>", "exec"), namespace)
    return namespace


def fixture_notebook_source(_checkout, source_sha, **_kwargs):
    return {
        "path": "colab/00_setup.ipynb",
        "source_sha": source_sha,
        "git_file_sha256": "1" * 64,
        "code_cells_sha256": "2" * 64,
    }


def load_colab_stage_helpers(root):
    namespace = {
        "DEST": root,
        "verified_notebook_source": fixture_notebook_source,
        "Path": Path,
        "datetime": datetime,
        "json": json,
        "os": os,
        "re": re,
        "timezone": timezone,
        "uuid": uuid,
    }
    return load_notebook_functions(
        notebook_cell_source("0371f3240d314d0e"),
        {
            "_atomic_colab_json",
            "begin_colab_stage",
            "write_colab_stage_manifest",
            "complete_colab_stage",
            "acquire_colab_verification_lock",
            "release_colab_verification_lock",
            "validate_clean_runtime_stage_evidence",
        },
        namespace,
    )


class ColabNotebookSetupTests(unittest.TestCase):
    def test_cli_notebook_helpers_require_exact_source_and_use_cli_verifier(self):
        source_sha = "a" * 40
        notebook_sha256 = "b" * 64
        with tempfile.TemporaryDirectory() as temporary:
            checkout = Path(temporary)
            verifier_path = checkout / "scripts" / "colab_notebook_source.py"
            verifier_path.parent.mkdir()
            verifier_path.write_text(
                "def verify_notebook_source(*args, **kwargs):\n"
                "    return ('browser', args, kwargs)\n"
                "def verify_cli_cell(*args, **kwargs):\n"
                "    return ('cli', args, kwargs)\n",
                encoding="utf-8",
            )
            for cell_id in ("acae54e37e7d407bbb7b55eff062a284", "0371f3240d314d0e"):
                namespace = {
                    "_QUANTLAB_CLI_SHA": source_sha,
                    "_QUANTLAB_CLI_NOTEBOOK_SHA256": notebook_sha256,
                }
                helper = load_notebook_functions(
                    notebook_cell_source(cell_id), {"verified_notebook_source"}, namespace
                )["verified_notebook_source"]
                result = helper(checkout, source_sha, also_executed=("cell",))
                self.assertEqual(result[0], "cli")
                self.assertEqual(result[1], (checkout, source_sha))
                self.assertEqual(
                    result[2],
                    {"notebook_sha256": notebook_sha256, "also_executed": ("cell",)},
                )
                with self.assertRaisesRegex(ValueError, "CLI SHA"):
                    helper(checkout, "c" * 40)

    def test_cli_attestations_are_operator_supplied_and_artifact_cells_emit_digests(self):
        preflight = notebook_cell_source("clean-runtime-preflight")
        recorder = notebook_cell_source("0371f3240d314d0e")
        self.assertIn('globals().get("_QUANTLAB_CLI_TIER")', preflight)
        self.assertIn('globals().get("_QUANTLAB_CLI_SEPARATION")', preflight)
        self.assertIn('input(', preflight)
        self.assertIn('globals().get("_QUANTLAB_CLI_TIER")', recorder)
        self.assertIn('globals().get("_QUANTLAB_CLI_SHA") is not None', recorder)

        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
        for index in (34, 35, 57, 59):
            cell = cells[index]
            with self.subTest(cell=index):
                compile(cell, f"colab/00_setup.ipynb#cell-{index}", "exec")
                self.assertIn('globals().get("_QUANTLAB_CLI_SHA")', cell)
                self.assertIn('QUANTLAB_CLI_ARTIFACT=', cell)
                self.assertIn("hashlib.sha256(", cell)
                self.assertIn("files.download", cell)

    def test_synthetic_frozen_holdout_cell_is_pinned_and_archived(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cell = next(
            cell for cell in notebook["cells"]
            if cell.get("id") == "synthetic-frozen-holdout"
        )
        source = "".join(cell.get("source", []))
        self.assertEqual(cell["cell_type"], "code")
        compile(source, "colab/00_setup.ipynb#synthetic-frozen-holdout", "exec")
        for expected in (
            '"synthetic-holdout"',
            'f"quantlab-holdout-{SOURCE_REVISION}-{_VERIFICATION_RUN_ID}"',
            '"--source-revision", SOURCE_REVISION',
            '"holdout-report.json"',
            'report.get("provider") != "synthetic"',
            'report.get("data_status") != "synthetic_only_not_market_evidence"',
            'report.get("verification_status") != "unverified"',
            'report.get("evaluation_status") != "exploratory"',
            'report.get("signal_rows") != 66',
            'report.get("one_shot_guarantee") is not False',
            'QUANTLAB_CLI_ARTIFACT=',
            'archive.testzip() is not None',
        ):
            self.assertIn(expected, source)
        smoke = notebook_cell_source("ef886762760247e68165a61b9a45327e")
        self.assertIn('if globals().get("_QUANTLAB_CLI_SHA") is not None:', smoke)
        self.assertLess(
            smoke.index('if globals().get("_QUANTLAB_CLI_SHA") is not None:'),
            smoke.index("t049_model_upload = files.upload()"),
        )
        backtest = notebook_cell_source("e470daee1bce42d6a936b3bb4c7d94fe")
        compile(backtest, "colab/00_setup.ipynb#synthetic-backtest", "exec")
        self.assertIn('f"quantlab-backtest-{SOURCE_REVISION}-{_VERIFICATION_RUN_ID}.zip"', backtest)
        self.assertIn("archive.write(report_path, report_path.name)", backtest)
        self.assertIn("QUANTLAB_CLI_ARTIFACT=", backtest)

    def test_cli_frozen_holdout_archives_exact_files_without_browser_download(self):
        source = notebook_cell_source("synthetic-frozen-holdout")
        source_sha = "a" * 40
        run_id = "20261226T190000Z-12345678"
        expected_files = {
            "training/model.qmodel", "training/training-job.json",
            "training/training-result.json", "training/model-comparison.json",
            "training/dataset-manifest.json", "training/source-revision.txt",
            "training/dataset/bars.parquet", "training/dataset/eligibility.parquet",
            "holdout/bars.parquet", "holdout/eligibility.parquet",
            "holdout-dataset-manifest.json", "holdout-snapshot.json",
            "holdout-report.json",
        }
        downloads = []
        messages = []
        colab = ModuleType("google.colab")
        colab.files = SimpleNamespace(download=downloads.append)

        def run_check(_name, command, **_kwargs):
            output = Path(command[command.index("--output-directory") + 1])
            for name in expected_files:
                path = output / name
                path.parent.mkdir(parents=True, exist_ok=True)
                if name == "holdout-report.json":
                    path.write_text(json.dumps({
                        "source_revision": source_sha,
                        "provider": "synthetic",
                        "data_status": "synthetic_only_not_market_evidence",
                        "verification_status": "unverified",
                        "evaluation_status": "exploratory",
                        "signal_rows": 66,
                        "one_shot_guarantee": False,
                    }), encoding="utf-8")
                else:
                    path.write_bytes(name.encode())

        with tempfile.TemporaryDirectory() as temporary:
            source = source.replace('Path("/content")', f"Path({temporary!r})")
            namespace = {
                "SOURCE_REVISION": source_sha,
                "_VERIFICATION_RUN_ID": run_id,
                "_QUANTLAB_CLI_SHA": source_sha,
                "Path": Path,
                "DEST": Path(temporary) / "checkout",
                "uv": "uv",
                "run_verification_check": run_check,
                "print": messages.append,
            }
            with patch.dict(sys.modules, {"google.colab": colab}):
                exec(compile(source, "<CLI frozen holdout cell>", "exec"), namespace)

            archive_path = Path(temporary) / f"quantlab-holdout-{source_sha}-{run_id}.zip"
            self.assertEqual(downloads, [])
            self.assertEqual(len(messages), 1)
            self.assertIn(f"QUANTLAB_CLI_ARTIFACT={archive_path} SHA256=", messages[0])
            with zipfile.ZipFile(archive_path) as archive:
                self.assertEqual(set(archive.namelist()), expected_files)
                self.assertIsNone(archive.testzip())

    def test_checkout_advance_requires_one_exact_origin_before_anonymous_fetch(self):
        advance = notebook_cell_source("a1f58cdbff034a5f")
        tree = ast.parse(advance)
        constants = {
            node.targets[0].id: ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in {"ANONYMOUS_GIT_CONFIG", "ANONYMOUS_GIT_ORIGIN"}
        }
        require_origin = load_notebook_functions(
            advance,
            {
                "advance_anonymous_git_environment", "run_advance_anonymous_git",
                "run_advance_git", "require_approved_origin",
            },
            {**constants, "os": os, "sp": subprocess},
        )["require_approved_origin"]
        approved = f"{constants['ANONYMOUS_GIT_ORIGIN']}\n"
        other = "https://example.invalid/other.git\n"
        for configured, resolved, allowed in (
            (approved, approved, True),
            (approved, other, False),
            (other, approved, False),
            (approved + other, approved, False),
            (approved, approved + other, False),
        ):
            outputs = [
                SimpleNamespace(returncode=0, stdout=value) for value in (configured, resolved)
            ]
            with (
                self.subTest(configured=configured, resolved=resolved),
                patch.object(subprocess, "run", side_effect=outputs),
            ):
                if allowed:
                    self.assertEqual(require_origin(Path("/fixture")), approved.rstrip("\n"))
                else:
                    with self.assertRaisesRegex(RuntimeError, "approved QuantLab"):
                        require_origin(Path("/fixture"))
        self.assertLess(
            advance.index("require_approved_origin(DEST)"),
            advance.index("fetch_advance_public_commit(DEST, next_sha)"),
        )
        self.assertNotIn("userdata", advance)

    def test_notebook_identity_rejects_invalid_sha_before_git(self):
        verify = runpy.run_path(str(NOTEBOOK.parents[1] / "scripts/colab_notebook_source.py"))[
            "verify_notebook_source"
        ]
        with patch.object(subprocess, "check_output") as git:
            for invalid in (None, "main", "a" * 39, "A" * 40, "g" * 64, "a" * 40 + "\n"):
                with self.subTest(sha=invalid), self.assertRaisesRegex(ValueError, "lowercase"):
                    verify(NOTEBOOK.parents[1], invalid)
            git.assert_not_called()

    def test_notebook_identity_checks_active_and_executed_code_against_git_blob(self):
        verify = runpy.run_path(str(NOTEBOOK.parents[1] / "scripts/colab_notebook_source.py"))[
            "verify_notebook_source"
        ]
        sha = "a" * 40
        source = "print('fixture')"
        pinned = {"cells": [{"cell_type": "code", "source": [source + "\n"]}]}
        blob = json.dumps(pinned).encode()
        active = {
            "metadata": {"colab": {"name": "00_setup.ipynb"}},
            "cells": [{"cell_type": "code", "source": source, "outputs": ["output"]}],
        }
        expected = hashlib.sha256(json.dumps([source], separators=(",", ":")).encode()).hexdigest()
        kernel = SimpleNamespace(get_parent=lambda: {"content": {"code": source}})
        ipython = SimpleNamespace(get_ipython=lambda: SimpleNamespace(kernel=kernel))
        reply = {"ipynb": active}
        colab = SimpleNamespace(_message=SimpleNamespace(blocking_request=lambda *a, **k: reply))
        def pinned_output(command, cwd):
            if command[1] == "ls-tree":
                return b"colab/00_setup.ipynb\n"
            return blob

        with (
            patch.object(subprocess, "check_output", side_effect=pinned_output) as git,
            patch.dict(sys.modules, {"google.colab": colab, "IPython": ipython}),
        ):
            identity = verify(NOTEBOOK.parents[1], sha, also_executed=(source,))
            self.assertEqual(
                git.call_args_list[:2],
                [
                    unittest.mock.call(
                        ["git", "ls-tree", "-r", "--name-only", sha, "--", "colab"],
                        cwd=NOTEBOOK.parents[1],
                    ),
                    unittest.mock.call(
                        ["git", "show", f"{sha}:colab/00_setup.ipynb"],
                        cwd=NOTEBOOK.parents[1],
                    ),
                ],
            )
            self.assertEqual(identity["git_file_sha256"], hashlib.sha256(blob).hexdigest())
            self.assertEqual(identity["code_cells_sha256"], expected)
            for stale_recorder in [None, "old recorder"]:
                with self.assertRaisesRegex(RuntimeError, "differs from the pinned workflow"):
                    verify(NOTEBOOK.parents[1], sha, also_executed=(stale_recorder,))
            kernel.get_parent = lambda: {"content": {"code": "old command"}}
            with self.assertRaisesRegex(RuntimeError, "differs from the pinned workflow"):
                verify(NOTEBOOK.parents[1], sha)
            kernel.get_parent = lambda: {"content": {"code": source}}
            active["cells"][0]["source"] = "old Drive copy"
            with self.assertRaisesRegex(RuntimeError, "differs from the pinned workflow"):
                verify(NOTEBOOK.parents[1], sha)
            reply.clear()
            with self.assertRaisesRegex(RuntimeError, "source is unavailable"):
                verify(NOTEBOOK.parents[1], sha)
        sync = notebook_cell_source("acae54e37e7d407bbb7b55eff062a284")
        self.assertLess(
            sync.index("verified_notebook_source(DEST, resolved_sha)"),
            sync.index("SOURCE_REVISION = resolved_sha"),
        )

    def test_interrupted_gate_rerun_is_pending_with_verified_notebook_identity(self):
        source = notebook_cell_source("0371f3240d314d0e")
        sha = "e" * 40
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            namespace = {
                "DEST": root,
                "_COLAB_LOCK_ROOT": root,
                "_COLAB_VERIFICATION_ROOT": root,
                "input": lambda prompt: "FREE",
            }
            exec(compile(source, "<recorder rerun>", "exec"), namespace)
            namespace["verified_notebook_source"] = fixture_notebook_source
            namespace["record_verification_check"] = lambda *a, **k: sha

            def read_gate():
                manifest = json.loads(namespace["_VERIFICATION_PATHS"][sha].read_bytes())
                gate = next(g for g in manifest["release_gates"] if g["gate"] == "Ruff")
                return gate["status"], manifest["results"][-1]

            def run(command, **_):
                if command == ["git", "rev-parse", "HEAD"]:
                    return SimpleNamespace(stdout=sha)
                if command == ["git", "status", "--porcelain"]:
                    return SimpleNamespace(stdout="")
                self.assertEqual(read_gate()[0], "pending")
                if command == ["interrupt"]:
                    raise KeyboardInterrupt
                return SimpleNamespace(returncode=0)

            with patch.object(subprocess, "run", side_effect=run):
                check = namespace["run_verification_check"]
                check("release-ruff", ["pass"])
                self.assertEqual(read_gate()[0], "passed")
                with self.assertRaises(KeyboardInterrupt):
                    check("release-ruff", ["interrupt"])
                gate, result = read_gate()
                self.assertEqual(
                    (gate, result["status"], result["exit_code"]), ("pending", "pending", None)
                )
                self.assertEqual(result["notebook_source"], fixture_notebook_source(root, sha))
                with patch.dict(
                    namespace,
                    {
                        "verified_notebook_source": unittest.mock.Mock(
                            side_effect=RuntimeError("stale notebook")
                        )
                    },
                ):
                    with self.assertRaisesRegex(RuntimeError, "stale notebook"):
                        check("release-ruff", ["must not run"])
                gate, result = read_gate()
                self.assertEqual((gate, result["notebook_source"]), ("pending", None))

    def test_clean_gate_imports_required_packages_inside_locked_uv_command(self):
        build = load_notebook_functions(
            notebook_cell_source("0371f3240d314d0e"),
            {"build_clean_runtime_setup_command"},
            {"Path": Path, "re": re},
        )["build_clean_runtime_setup_command"]
        command = build("b" * 40, project_path=Path("/fixture"))
        self.assertIn("--locked", command[:-1])
        imports = {
            alias.name
            for node in ast.walk(ast.parse(command[-1]))
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        self.assertLessEqual(
            {"quantlab_core", "fastapi", "duckdb", "cvxpy", "lightgbm", "pytest"}, imports
        )

    def test_recorder_restores_locked_tool_paths_after_kernel_restart(self):
        source = notebook_cell_source("0371f3240d314d0e")
        uv_path = Path("/content/quantlab-tools/uv-0.11.14/local/bin/uv")
        tool_paths = (str(uv_path.parent), "/content/nodeenv/bin")
        with patch.dict(os.environ, {"PATH": os.pathsep.join(("/usr/bin", *tool_paths))}):
            namespace = {}
            exec(compile(source, "<recorder restart harness>", "exec"), namespace)
            self.assertEqual(namespace["uv"], uv_path)
            for tool_path in tool_paths:
                self.assertEqual(os.environ["PATH"].split(os.pathsep).count(tool_path), 1)

            exec(compile(source, "<recorder repeat harness>", "exec"), namespace)
            for tool_path in tool_paths:
                self.assertEqual(os.environ["PATH"].split(os.pathsep).count(tool_path), 1)

    def test_stage_only_failure_is_exported_without_recorder_globals(self):
        export = notebook_cell_source("persist-verification-evidence")
        sha = "b" * 40
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stage = root / f"quantlab-stage-{sha}-source-sync-a2345678.json"
            stage.write_text(
                json.dumps({"source_sha": sha, "stage": "source-sync", "status": "pending"}),
                encoding="utf-8",
            )
            namespace = {"_COLAB_VERIFICATION_ROOT": root}
            exec(compile(export, "<setup-only evidence>", "exec"), namespace)
            with zipfile.ZipFile(namespace["archive_path"]) as archive:
                self.assertEqual(archive.read(f"{sha}/{stage.name}"), stage.read_bytes())
                index = json.loads(archive.read("index.json"))
                self.assertEqual(index["run_ids"], [])
                self.assertEqual(
                    index["records"][0]["sha256"], hashlib.sha256(stage.read_bytes()).hexdigest()
                )

    def test_verification_archive_export_uses_unique_no_overwrite_name(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        export = next(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if "COLAB_EVIDENCE_ARCHIVE=" in "".join(cell.get("source", []))
        )

        self.assertIn("import uuid", export)
        self.assertIn("{uuid.uuid4().hex[:8]}", export)
        self.assertIn('with zipfile.ZipFile(archive_path, "x"', export)
        self.assertIn("if archive_path.exists() or archive_path.is_symlink():", export)

    def test_verification_checks_write_isolated_logs_recorded_in_manifest(self):
        source_sha = "d" * 40
        recorder = notebook_cell_source("0371f3240d314d0e")

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            namespace = {
                "DEST": root,
                "SOURCE_REVISION": source_sha,
                "_COLAB_LOCK_ROOT": root,
                "_COLAB_VERIFICATION_ROOT": root,
                "_COLAB_RUNTIME_SESSION_ID": "local-session",
                "_COLAB_RUNTIME_EVIDENCE": {
                    "runtime_session_id": "local-session",
                    "runtime_tier": {
                        "value": "free",
                        "status": "operator_attested",
                        "evidence": "operator_attestation",
                    },
                    "separate_runtime": {"status": "unverified", "evidence": None},
                    "setup_state_classification": {"classification": "unverified"},
                },
            }
            exec(compile(recorder, "<verification recorder harness>", "exec"), namespace)
            namespace["verified_notebook_source"] = fixture_notebook_source
            namespace["record_verification_check"] = (
                lambda check_name, **kwargs: source_sha
            )

            def mocked_run(command, **kwargs):
                if command == ["git", "rev-parse", "HEAD"]:
                    return SimpleNamespace(returncode=0, stdout=source_sha)
                if command == ["git", "status", "--porcelain"]:
                    return SimpleNamespace(returncode=0, stdout="")
                self.assertEqual(command[0], "local-check")
                if kwargs.get("capture_output"):
                    return SimpleNamespace(
                        returncode=0, stdout='{"valid":true}\n', stderr="WARN"
                    )
                kwargs["stdout"].write(f"ONLY_{command[1]}\n")
                return SimpleNamespace(returncode=0)

            with patch.object(subprocess, "run", side_effect=mocked_run):
                namespace["run_verification_check"](
                    "first-check", ["local-check", "FIRST"]
                )
                namespace["run_verification_check"](
                    "second-check", ["local-check", "SECOND"]
                )
                captured = namespace["run_verification_check"](
                    "json-check", ["local-check", "JSON"], capture_stdout=True
                )
                self.assertEqual(captured.stdout, '{"valid":true}\n')

            manifest_path = namespace["_VERIFICATION_PATHS"][source_sha]
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            results = manifest["results"]
            self.assertEqual(
                [result["check"] for result in results],
                ["first-check", "second-check", "json-check"],
            )
            for result in results:
                self.assertEqual(
                    result["notebook_source"], fixture_notebook_source(root, source_sha)
                )
            log_paths = [Path(result["log_path"]) for result in results]
            self.assertEqual(len(set(log_paths)), 3)
            self.assertTrue(all(path.is_file() for path in log_paths))
            first_log, second_log, json_log = (
                path.read_text(encoding="utf-8") for path in log_paths
            )
            self.assertIn("ONLY_FIRST", first_log)
            self.assertNotIn("ONLY_SECOND", first_log)
            self.assertIn("ONLY_SECOND", second_log)
            self.assertNotIn("ONLY_FIRST", second_log)
            self.assertIn('{"valid":true}', json_log)
            self.assertIn("--- STDERR ---", json_log)
            self.assertIn("WARN", json_log)

    def test_verification_evidence_export_includes_each_check_log(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        export = next(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if 'archive.writestr("index.json", index)'
            in "".join(cell.get("source", []))
        )
        source_sha = "e" * 40
        run_id = "20261108T000000Z-a2345678"

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            log_paths = [
                root / f"quantlab-verification-{source_sha}-{run_id}-a1111111.log",
                root / f"quantlab-verification-{source_sha}-{run_id}-a2222222.log",
            ]
            for index, path in enumerate(log_paths):
                path.write_text(f"check {index}\n", encoding="utf-8")
            manifest_path = root / (
                f"quantlab-verification-{source_sha}-{run_id}.json"
            )
            manifest_path.write_text(
                json.dumps(
                    {
                        "source_sha": source_sha,
                        "run_id": run_id,
                        "results": [
                            {
                                "source_sha": source_sha,
                                "check": f"check-{index}",
                                "log_path": str(path),
                            }
                            for index, path in enumerate(log_paths)
                        ],
                    }
                ),
                encoding="utf-8",
            )
            previous_id = "20261107T000000Z-a1234567"
            previous = root / f"quantlab-verification-{source_sha}-{previous_id}.json"
            previous.write_text(json.dumps({
                "source_sha": source_sha, "run_id": previous_id, "results": []
            }), encoding="utf-8")
            # A restarted kernel has lost the recorder's in-memory paths and run ID.
            exec(compile(export, "<verification evidence export>", "exec"),
                 {"_COLAB_VERIFICATION_ROOT": root})

            archives = list(root.glob("quantlab-verification-evidence-*.zip"))
            self.assertEqual(len(archives), 1)
            with zipfile.ZipFile(archives[0], "r") as archive:
                members = set(archive.namelist())
                self.assertIn(f"{source_sha}/{manifest_path.name}", members)
                for path in log_paths:
                    self.assertIn(f"{source_sha}/{path.name}", members)
                index = json.loads(archive.read("index.json"))
                archived_files = {record["file"] for record in index["records"]}
                self.assertTrue({path.name for path in log_paths} <= archived_files)
                for record in index["records"]:
                    member = f"{record['source_sha']}/{record['file']}"
                    with self.subTest(file=record["file"]):
                        self.assertEqual(
                            record["sha256"],
                            hashlib.sha256(archive.read(member)).hexdigest(),
                        )
                self.assertIn(previous.name, archived_files)
                self.assertEqual(index["run_ids"], [previous_id, run_id])
                self.assertIsNone(index["run_id"])

    def test_t061_synthetic_hpo_browser_gate_reuses_pinned_generated_outputs(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
        optional_search = next(
            cell
            for cell in cells
            if 'run_quantlab_with_training_inputs(\n        "search"' in cell
        )
        guidance = next(
            cell for cell in cells if "## T061 synthetic HPO report import check" in cell
        )
        hpo_gate = next(
            cell for cell in cells if '"t061-synthetic-hyperparameter-search"' in cell
        )
        backtest = next(
            cell
            for cell in cells
            if "## Deterministic synthetic historical backtest release gate" in cell
        )

        self.assertGreater(cells.index(hpo_gate), cells.index(optional_search))
        self.assertEqual(cells.index(guidance) + 1, cells.index(hpo_gate))
        self.assertLess(cells.index(hpo_gate), cells.index(backtest))
        compile(hpo_gate, "colab/00_setup.ipynb#t061-hpo", "exec")
        for expected in (
            '"scripts/colab_workflows.py", "search"',
            '"--job-bundle", str(t061_job_path)',
            '"--dataset-manifest", str(t061_manifest_path)',
            '"--data-directory", str(t061_dataset_path)',
            '"--run-directory", str(t061_output)',
            '"--source-revision", SOURCE_REVISION',
            '"--candidates", str(t061_candidates_path)',
            '!= SOURCE_REVISION + "\\n"',
            't061_job.get("dataset", {}).get("provider") != "synthetic"',
            't061_manifest.get("provider") != "synthetic"',
            '"quantlab-hyperparameter-search-synthetic-v2"',
            '"feature_availability": {',
            '"eligibility_availability": {',
            '"synthetic_only_not_market_evidence"',
            '"license_review" in t061_search_report',
            '"verification_status": "unverified"',
            '"t061-research-models-hpo-browser"',
            '"--section", "research-models"',
            '"--synthetic-model-comparison-directory"',
            '"--synthetic-hyperparameter-search-report"',
            'str(t061_search_report_path)',
        ):
            self.assertIn(expected, hpo_gate)
        self.assertIn('run_verification_check(', hpo_gate)

    def test_t061_synthetic_model_comparison_vertical_is_pinned_and_allowlisted(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
        instructions = next(
            cell for cell in cells if "## T061 synthetic model comparison vertical" in cell
        )
        check = next(
            cell for cell in cells
            if cell.startswith("import hashlib\n") and "t061_output" in cell
        )
        for check_name in (
            "t061-focused-pytest", "t061-synthetic-model-comparison",
            "t061-frontend-unit-tests",
            "t061-frontend-typecheck", "t061-static-build",
            "t061-static-export-validation", "t061-research-models-browser",
        ):
            self.assertIn(f'"{check_name}"', check)
        self.assertIn(
            "TrainingRunTests::test_synthetic_fixture_runs_shared_ridge_training_and_hashes_outputs",
            check,
        )
        self.assertIn(
            "ApiTest::test_synthetic_manifest_comparison_import_requires_registered_exact_fixture",
            check,
        )
        self.assertIn('"--source-revision", SOURCE_REVISION', check)
        self.assertIn('"--synthetic-model-comparison-directory"', check)
        self.assertIn('str(t061_output)', check)
        self.assertLess(
            check.index('static_marker.write_text(SOURCE_REVISION + "\\n"'),
            check.index('"t061-research-models-browser"'),
        )
        recorder = next(cell for cell in cells if "def run_verification_check" in cell)
        self.assertIn('"status": "pending"', recorder)
        self.assertIn('if command[0] == "pnpm":', recorder)
        self.assertIn('check_env["CI"] = "true"', recorder)
        self.assertIn("env=check_env", recorder)
        for member in (
            "model.qmodel", "training-result.json", "model-comparison.json",
            "dataset-manifest.json", "training-job.json", "source-revision.txt",
        ):
            self.assertIn(f'"{member}"', check)
        self.assertIn(
            'expected_members = allowed | {"dataset/bars.parquet", "dataset/eligibility.parquet"}',
            check,
        )
        self.assertIn("path.is_symlink()", check)
        self.assertIn("SHA256SUMS.json", check)
        self.assertIn('with zipfile.ZipFile(archive_path, "r") as archive:', check)
        self.assertIn("archive.namelist() != expected_archive_members", check)
        self.assertIn("archive.testzip() is not None", check)
        self.assertIn("archived_manifest != manifest", check)
        self.assertIn('archived_manifest.get("source_sha") != SOURCE_REVISION', check)
        self.assertIn(
            "hashlib.sha256(archive.read(name)).hexdigest() != expected_sha", check
        )
        self.assertLess(
            check.index('with zipfile.ZipFile(archive_path, "r") as archive:'),
            check.index('files.download(str(archive_path))'),
        )
        self.assertIn("synthetic pipeline evidence only", instructions)

        archive_block = check[check.index("allowed = {"):]
        source_revision = "a" * 40
        fixture_members = (
            "model.qmodel", "training-result.json", "model-comparison.json",
            "dataset-manifest.json", "training-job.json", "source-revision.txt",
            "dataset/bars.parquet", "dataset/eligibility.parquet",
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for case, tamper in (("valid", False), ("tampered", True)):
                case_root = root / case
                case_root.mkdir()
                t061_output = case_root / f"quantlab-t061-{source_revision}"
                for member in fixture_members:
                    path = t061_output / member
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(f"synthetic:{member}".encode())
                downloads = []
                namespace = {
                    "SOURCE_REVISION": source_revision,
                    "t061_output": t061_output,
                    "Path": Path,
                    "hashlib": hashlib,
                    "json": json,
                    "stat": stat,
                    "zipfile": zipfile,
                    "files": SimpleNamespace(download=lambda path: downloads.append(path)),
                }
                executable = archive_block.replace(
                    'Path("/content")', f"Path({str(case_root)!r})"
                )
                if tamper:
                    model_path = t061_output / "model.qmodel"
                    read_bytes = Path.read_bytes
                    model_reads = 0

                    def tamper_archive_member(path):
                        nonlocal model_reads
                        content = read_bytes(path)
                        if path == model_path:
                            model_reads += 1
                            if model_reads == 2:
                                return content + b"tampered"
                        return content

                    with patch.object(Path, "read_bytes", new=tamper_archive_member):
                        with self.assertRaisesRegex(
                            ValueError, "T061 archive digest mismatch: model.qmodel"
                        ):
                            exec(compile(executable, "<T061 archive cell>", "exec"), namespace)
                    self.assertEqual(downloads, [])
                else:
                    exec(compile(executable, "<T061 archive cell>", "exec"), namespace)
                    self.assertEqual(
                        downloads, [str(case_root / f"quantlab-t061-{source_revision}.zip")]
                    )

    def test_model_backtest_smoke_reuses_or_uploads_only_matching_t061_archive(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        by_id = {cell.get("id"): "".join(cell.get("source", [])) for cell in notebook["cells"]}
        instructions = by_id["b6ded4c7a5234fcbb832b166aaf32122"]
        smoke = by_id["ef886762760247e68165a61b9a45327e"]

        archive_name = "quantlab-t061-1e355441ee2f9c2c32a79dcd1dc3709234bcccbf.zip"
        archive_sha256 = "cb55c4b19eae00a31ec1078ca54dcee476e661e3ad0770983d5d9d272fb684fd"
        self.assertIn(archive_name, instructions)
        self.assertIn(f't049_model_archive_name = "{archive_name}"', smoke)
        self.assertIn(f't049_model_archive_sha256 = "{archive_sha256}"', smoke)
        self.assertIn("t049_synced_model_archive = (", smoke)
        self.assertIn(
            '"t061-1e355441ee2f9c2c32a79dcd1dc3709234bcccbf-20261027T010712Z-2f5b7276"',
            smoke,
        )
        self.assertIn('with t049_model_archive.open("xb")', smoke)
        self.assertIn("t049_model_upload = files.upload()", smoke)
        self.assertIn('os.chdir("/content")', smoke)
        self.assertIn("finally:\n            os.chdir(t049_original_cwd)", smoke)
        self.assertIn("if set(t049_model_upload) != {t049_model_archive_name}", smoke)
        self.assertIn("Synced T061 archive SHA-256 does not match.", smoke)
        self.assertIn("Copied T061 archive SHA-256 does not match.", smoke)
        self.assertIn("Existing T061 archive SHA-256 does not match.", smoke)
        self.assertIn("Uploaded T061 archive SHA-256 does not match.", smoke)
        self.assertIn('str(t049_model_archive)', smoke)
        self.assertNotIn("quantlab-model-milestone-d231", smoke)

        setup = smoke.split("\nrun_verification_check(\n", 1)[0]
        archive_bytes = b"local T061 archive fixture"
        fixture_sha256 = hashlib.sha256(archive_bytes).hexdigest()

        def execute_setup(directory, upload):
            source = setup.replace(
                f't049_model_archive_sha256 = "{archive_sha256}"',
                f't049_model_archive_sha256 = "{fixture_sha256}"',
            )
            source = source.replace('Path("/content")', f"Path({str(directory)!r})")
            source = source.replace('os.chdir("/content")', f"os.chdir({str(directory)!r})")
            files_module = ModuleType("google.colab.files")
            files_module.upload = upload
            colab_module = ModuleType("google.colab")
            colab_module.files = files_module
            google_module = ModuleType("google")
            google_module.colab = colab_module
            namespace = {"DEST": directory / "QuantLab"}
            with patch.dict(
                sys.modules,
                {"google": google_module, "google.colab": colab_module},
            ):
                exec(compile(source, "<T049 notebook archive setup>", "exec"), namespace)
            return namespace

        def unexpected_upload():
            raise AssertionError("a matching or mismatched existing archive prompted upload")

        with tempfile.TemporaryDirectory() as temporary:
            existing = Path(temporary) / archive_name
            existing.write_bytes(archive_bytes)
            namespace = execute_setup(Path(temporary), unexpected_upload)
            self.assertEqual(namespace["t049_model_archive"], existing)

            tampered_bytes = b"tampered existing archive"
            existing.write_bytes(tampered_bytes)
            with self.assertRaisesRegex(ValueError, "Existing T061 archive SHA-256"):
                execute_setup(Path(temporary), unexpected_upload)
            self.assertEqual(existing.read_bytes(), tampered_bytes)

        with tempfile.TemporaryDirectory() as temporary:
            content_directory = Path(temporary)
            synced_archive = (
                content_directory
                / "QuantLab/artifacts/colab/verification"
                / "t061-1e355441ee2f9c2c32a79dcd1dc3709234bcccbf-20261027T010712Z-2f5b7276"
                / archive_name
            )
            synced_archive.parent.mkdir(parents=True)
            synced_archive.write_bytes(archive_bytes)
            namespace = execute_setup(content_directory, unexpected_upload)
            copied_archive = namespace["t049_model_archive"]
            self.assertEqual(copied_archive, content_directory / archive_name)
            self.assertEqual(copied_archive.read_bytes(), archive_bytes)
            self.assertEqual(
                hashlib.sha256(copied_archive.read_bytes()).hexdigest(), fixture_sha256
            )

        for source_case in ("wrong-hash", "symlink", "directory"):
            with tempfile.TemporaryDirectory() as temporary:
                content_directory = Path(temporary)
                synced_archive = (
                    content_directory
                    / "QuantLab/artifacts/colab/verification"
                    / "t061-1e355441ee2f9c2c32a79dcd1dc3709234bcccbf-20261027T010712Z-2f5b7276"
                    / archive_name
                )
                if source_case == "directory":
                    synced_archive.mkdir(parents=True)
                else:
                    synced_archive.parent.mkdir(parents=True)
                    if source_case == "symlink":
                        symlink_target = content_directory / "symlink-target.zip"
                        symlink_target.write_bytes(archive_bytes)
                        synced_archive.symlink_to(symlink_target)
                    else:
                        synced_archive.write_bytes(b"wrong synced archive")
                with self.subTest(source_case=source_case):
                    with self.assertRaisesRegex(ValueError, "Synced T061 archive"):
                        execute_setup(content_directory, unexpected_upload)

        for target_case in ("symlink", "directory"):
            with tempfile.TemporaryDirectory() as temporary:
                content_directory = Path(temporary)
                target_archive = content_directory / archive_name
                if target_case == "symlink":
                    target_archive.symlink_to(content_directory / "symlink-target.zip")
                else:
                    target_archive.mkdir()
                with self.subTest(target_case=target_case):
                    with self.assertRaises(ValueError):
                        execute_setup(content_directory, unexpected_upload)

        with tempfile.TemporaryDirectory() as temporary:
            upload_calls = []

            def upload_valid_archive():
                upload_calls.append(True)
                (Path.cwd() / archive_name).write_bytes(archive_bytes)
                return {archive_name: archive_bytes}

            namespace = execute_setup(Path(temporary), upload_valid_archive)
            uploaded_archive = namespace["t049_model_archive"]
            self.assertEqual(upload_calls, [True])
            self.assertEqual(
                hashlib.sha256(uploaded_archive.read_bytes()).hexdigest(), fixture_sha256
            )

        with tempfile.TemporaryDirectory() as temporary:
            tampered_upload = b"tampered uploaded archive"

            def upload_tampered_archive():
                (Path.cwd() / archive_name).write_bytes(tampered_upload)
                return {archive_name: tampered_upload}

            with self.assertRaisesRegex(ValueError, "Uploaded T061 archive SHA-256"):
                execute_setup(Path(temporary), upload_tampered_archive)
            self.assertEqual(
                (Path(temporary) / archive_name).read_bytes(), tampered_upload
            )

    def test_next_ridge_model_milestone_exports_a_pinned_synthetic_bundle(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
        milestone = next(
            cell
            for cell in cells
            if "## Synthetic Ridge portability check" in cell
        )
        check = next(
            cell for cell in cells if '"focused-ridge-model-export"' in cell
        )
        compile(check, "colab/00_setup.ipynb#ridge-model-portability-check", "exec")
        self.assertIn("exact checked-out SHA", milestone)
        self.assertIn(
            "runs the shared `quantlab_core.run_training_job` pipeline",
            milestone,
        )
        self.assertIn('register the matching `dataset-manifest.json`', milestone)
        self.assertIn("the result stays synthetic-only and unverified", milestone)
        self.assertIn('"scripts/export_synthetic_model_smoke.py"', check)
        self.assertIn('"--source-revision", SOURCE_REVISION', check)
        self.assertIn('"--output-directory", str(model_smoke_directory)', check)
        self.assertIn('manifest_path = model_smoke_directory / "dataset-manifest.json"', check)
        self.assertIn('manifest_sha256 != receipt.get("synthetic_fixture_manifest_sha256")', check)
        self.assertIn('archive.write(manifest_path, "dataset-manifest.json")', check)
        self.assertIn('"dataset-manifest.json": manifest_sha256', check)
        self.assertIn("archive.namelist()) != expected_members", check)
        self.assertIn('archive.write(training_result_path, "training-result.json")', check)
        self.assertIn('receipt.get("training_result_sha256")', check)
        browser_check = check.split('"t057-ridge-model-smoke-browser"', 1)[1].split(
            "finally:", 1
        )[0]
        self.assertIn('"--synthetic-model-smoke-archive"', browser_check)
        self.assertIn("str(model_smoke_archive)", browser_check)
        self.assertLess(check.index('"t057-ridge-model-smoke-browser"'), check.index(
            'files.download(str(model_smoke_archive))'
        ))
        self.assertIn('files.download(str(model_smoke_archive))', check)
        self.assertLess(
            cells.index(check),
            next(
                index
                for index, cell in enumerate(cells)
                if "## Full browser smoke release gate" in cell
            ),
        )

    def test_ridge_smoke_archive_is_downloadable_after_browser_failure(self):
        source_sha = "a" * 40
        downloads = []
        messages = []
        colab = ModuleType("google.colab")
        colab.files = SimpleNamespace(download=downloads.append)

        def run_check(name, command):
            if name == "t057-ridge-model-smoke-browser":
                self.assertTrue(
                    any(message.startswith("MODEL_SMOKE_ARCHIVE=") for message in messages)
                )
                raise subprocess.CalledProcessError(1, command)
            self.assertEqual(name, "focused-ridge-model-export")
            output = Path(command[command.index("--output-directory") + 1])
            output.mkdir()
            model = b"mock Ridge bundle"
            input_hashes = {"bars.parquet": "b" * 64, "eligibility.parquet": "c" * 64}
            manifest = json.dumps({"provider": "synthetic", "files": input_hashes}).encode()
            manifest_hash = hashlib.sha256(manifest).hexdigest()
            result = json.dumps({
                "dataset_manifest_sha256": manifest_hash,
                "input_files_sha256": input_hashes,
                "feature_availability": {
                    "mode": "synthetic", "signal_cutoff_minutes_after_close": 0
                },
                "eligibility_availability": {
                    "mode": "synthetic", "basis": "synthetic_generated_eligibility"
                },
            }).encode()
            receipt = {
                "source_sha": source_sha,
                "synthetic_only": True,
                "model_bundle_sha256": hashlib.sha256(model).hexdigest(),
                "synthetic_fixture_manifest_sha256": manifest_hash,
                "training_result_sha256": hashlib.sha256(result).hexdigest(),
            }
            (output / "model.qmodel").write_bytes(model)
            (output / "dataset-manifest.json").write_bytes(manifest)
            (output / "training-result.json").write_bytes(result)
            (output / "smoke-result.json").write_text(json.dumps(receipt), encoding="utf-8")

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = notebook_cell_source("ridge-model-portability-check").replace(
                'Path("/content")', "work_directory"
            )
            namespace = {
                "SOURCE_REVISION": source_sha,
                "DEST": root / "checkout",
                "work_directory": root,
                "uv": "uv",
                "json": json,
                "print": messages.append,
                "run_verification_check": run_check,
            }
            with patch.dict(sys.modules, {"google.colab": colab}):
                with self.assertRaises(subprocess.CalledProcessError) as error:
                    exec(compile(source, "<Ridge portability cell>", "exec"), namespace)

            self.assertEqual(len(downloads), 1)
            archive_path = Path(downloads[0])
            self.assertIn(str(archive_path), error.exception.cmd)
            archive_sha = hashlib.sha256(archive_path.read_bytes()).hexdigest()
            self.assertIn(f"MODEL_SMOKE_ARCHIVE={archive_path} SHA256={archive_sha}", messages)

    def test_t090_registered_model_backtest_uses_same_run_bundle_and_source_sha(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cell_id = "t090-registered-model-backtest-code"
        self.assertEqual(
            sum(cell.get("id") == cell_id for cell in notebook["cells"]), 1
        )
        cells = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
        export = next(
            index for index, cell in enumerate(cells)
            if '"focused-ridge-model-export"' in cell
        )
        guidance = next(
            index for index, cell in enumerate(cells)
            if "## T090 exact-SHA registered-model backtest vertical" in cell
        )
        check = notebook["cells"][guidance + 1]
        source = "".join(check.get("source", []))

        self.assertEqual(check.get("id"), cell_id)
        self.assertEqual(cells.index(source), guidance + 1)
        self.assertLess(export, guidance)
        compile(source, "colab/00_setup.ipynb#t090-registered-model-backtest", "exec")
        for expected in (
            '"t090-registered-model-backtest"',
            'model_smoke_archive',
            't090_model_bundle_sha256 = hashlib.sha256(t090_model_bundle).hexdigest()',
            't090_smoke_result.get("source_sha") != SOURCE_REVISION',
            't090_model_archive_sha256 != model_smoke_sha',
            '"--registered-ridge-backtest-only"',
            '"--model-source-sha", SOURCE_REVISION',
            '"--model-bundle-sha256", t090_model_bundle_sha256',
            '"--model-backtest-bundle-archive", str(t090_model_archive)',
            'run_verification_check(',
        ):
            self.assertIn(expected, source)
        self.assertNotIn("t049_model_source_sha", source)
        self.assertNotIn("88f4ab40ec9db695decddba078e445b6270d23d4", source)

    def test_t049_source_bound_ridge_backtest_cell_pins_distinct_model_and_app_shas(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
        guidance = next(
            i for i, cell in enumerate(cells)
            if "## T049 focused source-bound Ridge backtest vertical" in cell
        )
        focused = next(
            i for i, cell in enumerate(cells)
            if '"t049-source-bound-ridge-backtest"' in cell
        )
        full_smoke = next(
            i for i, cell in enumerate(cells)
            if "## Full browser smoke release gate" in cell
        )
        self.assertEqual(focused, guidance + 1)
        self.assertLess(focused, full_smoke)
        source = cells[focused]
        compile(source, "colab/00_setup.ipynb#t049-ridge-backtest", "exec")
        for expected in (
            't049_model_source_sha = "1e355441ee2f9c2c32a79dcd1dc3709234bcccbf"',
            't049_model_bundle_sha256 = "'
            '41a1321b961eaf0134b9d0f56ca79949a7f0f656c067c4ce035e49c23a8df43f"',
            't049_model_archive_sha256 = "'
            'cb55c4b19eae00a31ec1078ca54dcee476e661e3ad0770983d5d9d272fb684fd"',
            '"t061-1e355441ee2f9c2c32a79dcd1dc3709234bcccbf-20261027T010712Z-2f5b7276"',
            '"quantlab-t061-1e355441ee2f9c2c32a79dcd1dc3709234bcccbf.zip"',
            '"--registered-ridge-backtest-only"',
            '"--model-source-sha", t049_model_source_sha',
            '"--model-bundle-sha256", t049_model_bundle_sha256',
            '"scripts/colab_browser_smoke.py"',
        ):
            self.assertIn(expected, source)
        self.assertIn("SOURCE_REVISION == t049_model_source_sha", source)
        self.assertIn("exact accepted T061 synthetic Ridge archive", cells[guidance])

    def test_locked_workspace_runs_core_workflows_outside_notebook_kernel(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = notebook["cells"]
        setup_index = next(
            index
            for index, cell in enumerate(cells)
            if '"sync", "--locked", "--all-packages", "--all-groups"'
            in "".join(cell.get("source", []))
        )
        setup = "".join(cells[setup_index]["source"])

        cd_index = next(
            index
            for index, cell in enumerate(cells)
            if "os.chdir(DEST)" in "".join(cell.get("source", []))
        )
        training_helper = next(
            "".join(cell.get("source", []))
            for cell in cells
            if "def run_quantlab_with_training_inputs" in "".join(cell.get("source", []))
        )
        self.assertIn('"sync", "--locked", "--all-packages", "--all-groups"', setup)
        self.assertLess(cd_index, setup_index)
        self.assertIn('"python", "install", "3.12.10"', setup)
        self.assertIn('UV_PREFIX = Path("/content/quantlab-tools/uv-0.11.14")', setup)
        self.assertIn('uv = UV_PREFIX / "local" / "bin" / "uv"', setup)
        self.assertIn('uv_version.split()[:2] != ["uv", "0.11.14"]', setup)
        self.assertIn('os.environ["PATH"] = f"{uv.parent}:{os.environ[\'PATH\']}"', setup)
        locked_python = '"--python",\n            "3.12.10"'
        self.assertIn('"--project",\n            str(DEST)', training_helper)
        self.assertIn("cwd=DEST", training_helper)
        self.assertIn(locked_python, training_helper)
        self.assertNotIn("%pip -q install -r", setup)
        self.assertNotIn("%pip -q install --no-deps -e", setup)
        self.assertFalse(
            any("from quantlab_core import" in "".join(cell.get("source", [])) for cell in cells)
        )

    def test_core_workflow_cells_use_locked_subprocess_cli(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
        helper = next(cell for cell in cells if "def run_quantlab_with_training_inputs" in cell)
        validate = next(cell for cell in cells if '"validate-training"' in cell)
        train = next(
            cell
            for cell in cells
            if '"train"' in cell and "run_quantlab_with_training_inputs" in cell
        )
        search = next(
            cell
            for cell in cells
            if '"search"' in cell and "run_quantlab_with_training_inputs" in cell
        )
        search_guidance = next(
            cell for cell in cells if "Optional bounded hyperparameter search" in cell
        )
        training_guidance = next(
            cell for cell in cells if "Load the job and reviewed data manifest" in cell
        )
        backtest = next(cell for cell in cells if '"synthetic-backtest"' in cell)

        command_cells = (
            (validate, "validate-training"),
            (train, "train"),
            (search, "search"),
        )
        for command_cell, command in command_cells:
            self.assertIn("run_quantlab_with_training_inputs(", command_cell)
            self.assertIn(f'"{command}"', command_cell)
        self.assertIn('"scripts/colab_workflows.py"', helper)
        self.assertIn('"--job-bundle"', helper)
        self.assertIn('"--dataset-manifest"', helper)
        self.assertIn("synthetic_only_not_market_evidence", search_guidance)
        self.assertIn("with no rights fields", search_guidance)
        for required_scope in (
            "personal_research_allowed",
            "source_retention_allowed",
            "derived_artifacts_allowed",
            "cloud_processing_allowed",
            "local_visualization_allowed",
            "redistribution_allowed",
        ):
            self.assertIn(required_scope, training_guidance)
            self.assertIn(required_scope.replace("_allowed", ""), search_guidance)
        self.assertIn("rights_review_version: 2", training_guidance)
        self.assertIn("strict JSON booleans", training_guidance)
        self.assertIn("first four scopes must be `true`", training_guidance)
        self.assertIn("do not gate Colab training or search", training_guidance)
        self.assertIn("rights_review_version: 2", search_guidance)
        self.assertIn("strict booleans for all six review scopes", search_guidance)
        self.assertIn("Legacy provider reports remain readable as incomplete", search_guidance)
        self.assertIn("missing scopes are never inferred", search_guidance)
        self.assertIn('"--python"', backtest)
        self.assertIn('"3.12.10"', backtest)
        self.assertIn('"--project"', backtest)
        self.assertIn("str(DEST)", backtest)
        self.assertIn("cwd=DEST", backtest)
        self.assertIn('"scripts/colab_workflows.py"', backtest)
        self.assertIn('"--output"', backtest)

    def test_colab_workflow_cli_declares_notebook_commands(self):
        source = (NOTEBOOK.parents[1] / "scripts" / "colab_workflows.py").read_text(
            encoding="utf-8"
        )
        for command in ("validate-training", "train", "search", "synthetic-backtest"):
            self.assertIn(f'commands.add_parser("{command}")', source)
        required_options = (
            "--job-bundle",
            "--dataset-manifest",
            "--data-directory",
            "--source-revision",
        )
        for option in required_options:
            self.assertIn(f'add_argument("{option}"', source)

    def test_colab_toolchains_and_browser_install_remain_pinned(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
        setup = next(cell for cell in cells if '"sync", "--locked"' in cell)
        browser = next(
            cell
            for cell in cells
            if "playwright==1.63.0" in cell and '"install", "--with-deps", "chromium"' in cell
        )

        for requirement in (
            'get_ipython().run_line_magic("pip", "-q install --no-deps '
            '--force-reinstall --prefix /content/quantlab-tools/uv-0.11.14 uv==0.11.14")',
            '"python", "install", "3.12.10"',
            '"--python", "3.12.10"',
            '"--with", "nodeenv==1.9.1"',
            '"nodeenv", "--node=22.14.0", "/content/nodeenv"',
            'node_bin = Path("/content/nodeenv/bin")',
            'if node.is_file() and (node_bin / "npm").is_file()',
            '"--prefix", "/content/nodeenv", "pnpm@11.1.2"',
            '[node, "--version"], check=True, capture_output=True',
            '[pnpm, "--version"], check=True, capture_output=True',
            'pnpm_env["CI"] = "true"',
            'subprocess.run([pnpm, "install", "--frozen-lockfile"], check=True, env=pnpm_env)',
        ):
            self.assertIn(requirement, setup)
        self.assertIn('!= "v22.14.0"', setup)
        self.assertIn('!= "11.1.2"', setup)
        self.assertIn(
            "compatible Node 22.14.0/pnpm 11.1.2 install",
            cells[cells.index(setup) - 1],
        )
        self.assertIn("playwright==1.63.0", browser)
        self.assertIn('"install", "--with-deps", "chromium"', browser)
        self.assertIn('"python", "-c",', browser)
        self.assertIn("p.chromium.launch(headless=True)", browser)
        self.assertIn("browser.close()", browser)
        self.assertIn("Chromium headless launch check passed.", browser)
        self.assertIn("COLAB_SETUP_SOURCE_SHA=", browser)
        self.assertIn("COLAB_SETUP_SOURCE_SHA=", setup)
        self.assertLess(cells.index(setup), cells.index(browser))

    def test_setup_stage_manifests_stay_pending_until_atomic_completion(self):
        source = notebook_cell_source("acae54e37e7d407bbb7b55eff062a284")
        namespace = {
            "Path": Path,
            "datetime": datetime,
            "json": json,
            "os": os,
            "re": re,
            "timezone": timezone,
            "uuid": uuid,
        }
        helpers = load_notebook_functions(
            source,
            {
                "_atomic_colab_json",
                "begin_colab_stage",
                "write_colab_stage_manifest",
                "complete_colab_stage",
            },
            namespace,
        )
        source_sha = "a" * 40

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch("os.replace", wraps=os.replace) as atomic_replace:
                passed_path, passed_record = helpers["begin_colab_stage"](
                    "dependency-test", source_sha, root=root
                )
                self.assertEqual(passed_record["status"], "pending")
                self.assertEqual(
                    json.loads(passed_path.read_text(encoding="utf-8"))["source_sha"],
                    source_sha,
                )
                helpers["complete_colab_stage"](
                    passed_path, passed_record, evidence={"local_harness": "passed"}
                )
                passed_manifest = json.loads(passed_path.read_text(encoding="utf-8"))
                self.assertEqual(passed_manifest["status"], "passed")
                self.assertEqual(
                    passed_manifest["evidence"]["local_harness"], "passed"
                )
                self.assertGreaterEqual(atomic_replace.call_count, 2)

            failed_path, _ = helpers["begin_colab_stage"](
                "preflight-test", source_sha, root=root
            )
            with self.assertRaisesRegex(RuntimeError, "simulated failure"):
                raise RuntimeError("simulated failure")
            self.assertEqual(
                json.loads(failed_path.read_text(encoding="utf-8"))["status"],
                "pending",
            )

            interrupted_path, _ = helpers["begin_colab_stage"](
                "chromium-test", source_sha, root=root
            )
            with self.assertRaises(KeyboardInterrupt):
                raise KeyboardInterrupt
            self.assertEqual(
                json.loads(interrupted_path.read_text(encoding="utf-8"))["status"],
                "pending",
            )
            self.assertEqual(list(root.glob("*.tmp")), [])
            self.assertEqual(list(root.glob(".*.tmp")), [])

        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = {
            cell.get("id"): "".join(cell.get("source", []))
            for cell in notebook["cells"]
        }
        for cell_id, stage_name in (
            ("acae54e37e7d407bbb7b55eff062a284", '"source-sync"'),
            ("clean-runtime-preflight", '"clean-runtime-preflight"'),
            ("8dd0d8092fe74a7c96281538738b07e2", '"locked-environment"'),
            ("d2d63d9e26d14d938bf74d785b9c3410", '"chromium-install"'),
            ("a1f58cdbff034a5f", '"active-checkout-advance"'),
            ("clean-runtime-setup-check-code", '"clean-runtime-release-setup"'),
        ):
            self.assertIn(stage_name, cells[cell_id])
            self.assertIn("begin_colab_stage(", cells[cell_id])

    def test_clean_preflight_classifies_only_paths_and_requires_operator_attestation(self):
        source = notebook_cell_source("clean-runtime-preflight")
        namespace = {"Path": Path}
        helpers = load_notebook_functions(
            source,
            {"classify_clean_runtime_state", "clean_runtime_attestation"},
            namespace,
        )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            content_root = root / "content"
            home = root / "home"
            checkout = content_root / "QuantLab"
            checkout.mkdir(parents=True)
            home.mkdir()

            clean = helpers["classify_clean_runtime_state"](
                checkout, content_root, home
            )
            self.assertEqual(clean["classification"], "setup-state-clean")
            prior_checkout = content_root / "prior-run"
            (prior_checkout / ".git").mkdir(parents=True)
            contaminated = helpers["classify_clean_runtime_state"](
                checkout, content_root, home
            )
            self.assertEqual(contaminated["classification"], "existing-setup-state")
            self.assertEqual(contaminated["other_checkouts"], [str(prior_checkout)])
            (prior_checkout / ".git").rmdir()
            prior_checkout.rmdir()
            (checkout / ".venv").mkdir()
            dirty = helpers["classify_clean_runtime_state"](
                checkout, content_root, home
            )
            self.assertEqual(dirty["classification"], "existing-setup-state")
            self.assertIn("project virtual environment", dirty["existing_setup"])

        unknown = helpers["clean_runtime_attestation"]("", "", "local-session")
        self.assertEqual(unknown["runtime_tier"]["status"], "unverified")
        self.assertEqual(unknown["runtime_tier"]["value"], None)
        self.assertEqual(unknown["separate_runtime"]["status"], "unverified")
        self.assertIn("not a Colab runtime ID", unknown["runtime_session_id_source"])

        attested = helpers["clean_runtime_attestation"](
            "FREE", "SEPARATE", "local-session"
        )
        self.assertEqual(attested["runtime_tier"]["value"], "free")
        self.assertEqual(attested["runtime_tier"]["status"], "operator_attested")
        self.assertEqual(attested["separate_runtime"]["status"], "operator_attested")
        self.assertIn('type FREE', source)
        self.assertIn('type SEPARATE', source)
        self.assertNotIn(
            'runtime_kind = (\n        "clean-runtime-release"', source
        )

        runtime_tier = load_notebook_functions(
            notebook_cell_source("0371f3240d314d0e"),
            {"runtime_tier_attestation"},
            {},
        )["runtime_tier_attestation"]
        self.assertEqual(runtime_tier("FREE")["status"], "operator_attested")
        self.assertEqual(runtime_tier("")["status"], "unverified")

    def test_verification_holds_the_shared_nonblocking_lock_through_subprocess(self):
        helpers = load_notebook_functions(
            notebook_cell_source("acae54e37e7d407bbb7b55eff062a284"),
            {"acquire_colab_verification_lock", "release_colab_verification_lock"},
            {
                "Path": Path,
                "datetime": datetime,
                "json": json,
                "os": os,
                "re": re,
                "timezone": timezone,
                "uuid": uuid,
            },
        )
        recorder_source = notebook_cell_source("0371f3240d314d0e")
        source_sha = "b" * 40

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            namespace = {
                "DEST": root,
                "SOURCE_REVISION": source_sha,
                "_COLAB_LOCK_ROOT": root,
                "_COLAB_VERIFICATION_ROOT": root,
                "_COLAB_RUNTIME_SESSION_ID": "local-session",
                "_COLAB_RUNTIME_EVIDENCE": {
                    "runtime_session_id": "local-session",
                    "runtime_tier": {
                        "value": "free",
                        "status": "unverified",
                        "evidence": None,
                    },
                    "separate_runtime": {"status": "unverified", "evidence": None},
                    "setup_state_classification": {"classification": "unverified"},
                },
                "input": lambda prompt: "",
            }
            exec(
                compile(recorder_source, "<verification recorder harness>", "exec"),
                namespace,
            )
            namespace["verified_notebook_source"] = fixture_notebook_source
            namespace["record_verification_check"] = (
                lambda check_name, **kwargs: source_sha
            )
            lock_conflicts = []

            def mocked_run(command, **kwargs):
                if command == ["local-check"]:
                    try:
                        helpers["acquire_colab_verification_lock"](
                            "checkout-advance-contender", source_sha, root=root
                        )
                    except RuntimeError as error:
                        lock_conflicts.append(str(error))
                    else:
                        self.fail(
                            "Checkout advance acquired the lock during verification."
                        )
                    return SimpleNamespace(returncode=0)
                if command == ["git", "rev-parse", "HEAD"]:
                    return SimpleNamespace(returncode=0, stdout=source_sha)
                if command == ["git", "status", "--porcelain"]:
                    return SimpleNamespace(returncode=0, stdout="")
                self.fail(f"Unexpected recorder subprocess command: {command!r}")

            with patch.object(subprocess, "run", side_effect=mocked_run):
                with self.assertRaisesRegex(RuntimeError, "remains pending"):
                    namespace["run_verification_check"](
                        "unattested-tier-harness", ["local-check"]
                    )
                pending_manifest_path = namespace["_VERIFICATION_PATHS"][source_sha]
                pending_manifest = json.loads(
                    pending_manifest_path.read_text(encoding="utf-8")
                )
                self.assertEqual(pending_manifest["results"][0]["status"], "pending")
                self.assertEqual(pending_manifest["runtime_policy"]["status"], "pending")

                namespace["_COLAB_RUNTIME_EVIDENCE"]["runtime_tier"] = {
                    "value": "free",
                    "status": "operator_attested",
                    "evidence": "operator_attestation",
                }
                namespace["run_verification_check"](
                    "local-lock-harness", ["local-check"]
                )

            self.assertEqual(len(lock_conflicts), 1)
            manifest_path = namespace["_VERIFICATION_PATHS"][source_sha]
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["results"][0]["status"], "pending")
            self.assertEqual(manifest["results"][1]["status"], "passed")
            self.assertEqual(manifest["runtime_evidence"]["runtime_kind"], "unverified")
            self.assertEqual(
                manifest["runtime_policy"]["status"], "operator_attested"
            )
            self.assertEqual(
                manifest["runtime_evidence"]["runtime_tier"]["status"],
                "operator_attested",
            )
            released = namespace["acquire_colab_verification_lock"](
                "post-check", source_sha, root=root
            )
            namespace["release_colab_verification_lock"](released)

        advance = notebook_cell_source("a1f58cdbff034a5f")
        self.assertIn('"active-checkout-advance", previous_sha', advance)
        self.assertIn("acquire_colab_verification_lock(", advance)
        self.assertIn('"quantlab-verification.lock"', recorder_source)
        self.assertIn("release_colab_verification_lock(checkout_lock)", advance)

    def test_clean_runtime_stage_validator_requires_same_sha_session_and_attestations(self):
        source_sha = "c" * 40
        runtime_session_id = "runtime-session"
        stages = (
            "source-sync",
            "clean-runtime-preflight",
            "locked-environment",
            "chromium-install",
        )

        def populate(
            root,
            *,
            bad_sha=None,
            bad_session=None,
            separate_status="operator_attested",
            release_gate_ready=True,
            pending_stage=None,
        ):
            helpers = load_colab_stage_helpers(root)
            for stage in stages:
                evidence = {"runtime_session_id": runtime_session_id,
                            "notebook_source": fixture_notebook_source(root, source_sha)}
                if stage == "source-sync":
                    evidence["resolved_source_sha"] = source_sha
                if stage == "clean-runtime-preflight":
                    evidence.update(
                        {
                            "release_gate_ready": release_gate_ready,
                            "setup_state_classification": {
                                "classification": "setup-state-clean"
                            },
                            "runtime_tier": {
                                "value": "free",
                                "status": "operator_attested",
                                "evidence": "operator_attestation",
                            },
                            "separate_runtime": {
                                "status": separate_status,
                                "evidence": "operator_attestation"
                                if separate_status == "operator_attested"
                                else None,
                            },
                        }
                    )
                if stage == bad_session:
                    evidence["runtime_session_id"] = "different-runtime"
                path, record = helpers["begin_colab_stage"](
                    stage, source_sha, evidence=evidence, root=root
                )
                if stage == bad_sha:
                    record["source_sha"] = "d" * 40
                if stage != pending_stage:
                    helpers["complete_colab_stage"](path, record)
            return helpers

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            helpers = populate(root)
            validated = helpers["validate_clean_runtime_stage_evidence"](
                source_sha, runtime_session_id, fixture_notebook_source(root, source_sha), root=root
            )
            self.assertEqual(set(validated), set(stages))

        for bad_sha, bad_session, separate_status, release_gate_ready, pending_stage, error in (
            ("chromium-install", None, "operator_attested", True, None, "SHA mismatch"),
            (None, "locked-environment", "operator_attested", True, None, "another runtime"),
            (None, None, "unverified", True, None, "separate clean runtime"),
            (None, None, "operator_attested", False, None, "not release-gate ready"),
            (None, None, "operator_attested", True, "locked-environment", "not passed"),
        ):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                helpers = populate(
                    root,
                    bad_sha=bad_sha,
                    bad_session=bad_session,
                    separate_status=separate_status,
                    release_gate_ready=release_gate_ready,
                    pending_stage=pending_stage,
                )
                with self.assertRaisesRegex(RuntimeError, error):
                    helpers["validate_clean_runtime_stage_evidence"](
                        source_sha, runtime_session_id, fixture_notebook_source(root, source_sha),
                        root=root
                    )

        clean_wrapper = notebook_cell_source("clean-runtime-setup-check-code")
        self.assertIn("run_verification_check(", clean_wrapper)
        self.assertIn('"verified_setup_stages"', clean_wrapper)

    def test_clean_runtime_verification_api_rechecks_stage_evidence_and_separation(self):
        source_sha = "e" * 40
        session_id = "runtime-session"
        recorder_source = notebook_cell_source("0371f3240d314d0e")

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            namespace = {
                "DEST": root,
                "SOURCE_REVISION": source_sha,
                "CLEAN_RUNTIME_PREFLIGHT_SHA": source_sha,
                "_COLAB_LOCK_ROOT": root,
                "_COLAB_STAGE_ROOT": root,
                "_COLAB_VERIFICATION_ROOT": root,
                "_COLAB_RUNTIME_SESSION_ID": session_id,
                "_COLAB_RUNTIME_EVIDENCE": {
                    "runtime_session_id": session_id,
                    "runtime_tier": {
                        "value": "free",
                        "status": "operator_attested",
                        "evidence": "operator_attestation",
                    },
                    "separate_runtime": {"status": "unverified", "evidence": None},
                    "setup_state_classification": {
                        "classification": "setup-state-clean"
                    },
                },
            }
            exec(compile(recorder_source, "<clean-runtime recorder harness>", "exec"), namespace)
            namespace["verified_notebook_source"] = fixture_notebook_source
            namespace["record_verification_check"] = (
                lambda check_name, **kwargs: source_sha
            )
            clean_command = namespace["build_clean_runtime_setup_command"](
                source_sha, project_path=root
            )
            with patch.object(subprocess, "run", side_effect=AssertionError("must stay pending")):
                with self.assertRaisesRegex(RuntimeError, "separate runtime"):
                    namespace["run_verification_check"](
                        "release-clean-runtime-setup", clean_command, cwd=root
                    )

                namespace["_COLAB_RUNTIME_EVIDENCE"]["separate_runtime"] = {
                    "status": "operator_attested",
                    "evidence": "operator_attestation",
                }
                with self.assertRaisesRegex(RuntimeError, "Missing source-sync"):
                    namespace["run_verification_check"](
                        "release-clean-runtime-setup", clean_command, cwd=root
                    )

            manifest_path = namespace["_VERIFICATION_PATHS"][source_sha]
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(
                [result["status"] for result in manifest["results"]],
                ["pending", "pending"],
            )

    def test_clean_runtime_api_rejects_arbitrary_success_command_and_stays_pending(self):
        source_sha = "9" * 40
        session_id = "runtime-session"
        recorder_source = notebook_cell_source("0371f3240d314d0e")
        stages = (
            "source-sync",
            "clean-runtime-preflight",
            "locked-environment",
            "chromium-install",
        )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            namespace = {
                "DEST": root,
                "SOURCE_REVISION": source_sha,
                "CLEAN_RUNTIME_PREFLIGHT_SHA": source_sha,
                "_COLAB_LOCK_ROOT": root,
                "_COLAB_STAGE_ROOT": root,
                "_COLAB_VERIFICATION_ROOT": root,
                "_COLAB_RUNTIME_SESSION_ID": session_id,
                "_COLAB_RUNTIME_EVIDENCE": {
                    "runtime_session_id": session_id,
                    "runtime_tier": {
                        "value": "free",
                        "status": "operator_attested",
                        "evidence": "operator_attestation",
                    },
                    "separate_runtime": {
                        "status": "operator_attested",
                        "evidence": "operator_attestation",
                    },
                    "setup_state_classification": {
                        "classification": "setup-state-clean"
                    },
                },
            }
            exec(compile(recorder_source, "<clean-runtime command harness>", "exec"), namespace)
            namespace["verified_notebook_source"] = fixture_notebook_source
            namespace["record_verification_check"] = (
                lambda check_name, **kwargs: source_sha
            )
            for stage in stages:
                evidence = {"runtime_session_id": session_id,
                            "notebook_source": fixture_notebook_source(root, source_sha)}
                if stage == "source-sync":
                    evidence["resolved_source_sha"] = source_sha
                if stage == "clean-runtime-preflight":
                    evidence.update(
                        {
                            "release_gate_ready": True,
                            "setup_state_classification": {
                                "classification": "setup-state-clean"
                            },
                            "runtime_tier": {
                                "value": "free",
                                "status": "operator_attested",
                            },
                            "separate_runtime": {"status": "operator_attested"},
                        }
                    )
                stage_path, stage_record = namespace["begin_colab_stage"](
                    stage, source_sha, evidence=evidence, root=root
                )
                namespace["complete_colab_stage"](stage_path, stage_record)

            with patch.object(subprocess, "run", side_effect=AssertionError("must stay pending")):
                with self.assertRaisesRegex(RuntimeError, "exact pinned setup command"):
                    namespace["run_verification_check"](
                        "release-clean-runtime-setup",
                        ["python", "-c", "pass"],
                        cwd=root,
                    )

            manifest_path = namespace["_VERIFICATION_PATHS"][source_sha]
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(len(manifest["results"]), 1)
            self.assertEqual(manifest["results"][0]["status"], "pending")
            clean_gate = next(
                gate
                for gate in manifest["release_gates"]
                if gate["gate"] == "setup in a separate clean Colab runtime"
            )
            self.assertEqual(
                clean_gate["status"], "pending"
            )

    def test_verification_lock_conflict_does_not_mutate_existing_run_manifest(self):
        source_sha = "8" * 40
        recorder_source = notebook_cell_source("0371f3240d314d0e")

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            namespace = {
                "DEST": root,
                "SOURCE_REVISION": source_sha,
                "_COLAB_LOCK_ROOT": root,
                "_COLAB_STAGE_ROOT": root,
                "_COLAB_VERIFICATION_ROOT": root,
                "_COLAB_RUNTIME_SESSION_ID": "local-session",
            }
            exec(
                compile(
                    recorder_source,
                    "<verification lock conflict harness>",
                    "exec",
                ),
                namespace,
            )
            namespace["verified_notebook_source"] = fixture_notebook_source
            namespace["record_verification_check"] = (
                lambda check_name, **kwargs: source_sha
            )
            log_path = root / "existing-run.log"
            manifest_path = root / "existing-run.json"
            manifest_path.write_text('{"sentinel":"preserve"}\n', encoding="utf-8")
            namespace["_VERIFICATION_PATHS"][source_sha] = manifest_path
            namespace["_VERIFICATION_RESULTS"][source_sha] = []
            namespace["_VERIFICATION_RELEASE_GATES"][source_sha] = [
                {
                    "gate": "serial full Python suite with pytest --durations=20",
                    "status": "pending",
                    "source_sha": source_sha,
                }
            ]
            before = manifest_path.read_bytes()
            active_lock = namespace["acquire_colab_verification_lock"](
                "active-verification", source_sha, root=root
            )
            try:
                with self.assertRaisesRegex(RuntimeError, "already running"):
                    namespace["run_verification_check"](
                        "local-lock-conflict", ["local-check"]
                    )
            finally:
                namespace["release_colab_verification_lock"](active_lock)

            self.assertEqual(manifest_path.read_bytes(), before)
            self.assertEqual(namespace["_VERIFICATION_RESULTS"][source_sha], [])
            self.assertFalse(log_path.exists())

    def test_locked_environment_and_browser_failures_leave_pending_stage_manifests(self):
        source_sha = "f" * 40
        setup_source = notebook_cell_source("8dd0d8092fe74a7c96281538738b07e2")
        magic = (
            'get_ipython().run_line_magic("pip", '
            '"-q install --no-deps --force-reinstall --prefix '
            '/content/quantlab-tools/uv-0.11.14 uv==0.11.14")'
        )
        self.assertIn(magic, setup_source)
        setup_source = setup_source.replace(
            magic, 'subprocess.run(["simulated-partial-install"], check=True)', 1
        )
        browser_source = notebook_cell_source("d2d63d9e26d14d938bf74d785b9c3410")

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            namespace = load_colab_stage_helpers(root)
            namespace.update(
                {
                    "SOURCE_REVISION": source_sha,
                    "_COLAB_STAGE_ROOT": root,
                    "_COLAB_LOCK_ROOT": root,
                    "uv": root / "uv",
                }
            )
            with patch.object(
                subprocess,
                "run",
                side_effect=subprocess.CalledProcessError(1, "simulated-partial-install"),
            ):
                with self.assertRaises(subprocess.CalledProcessError):
                    exec(compile(setup_source, "<locked environment harness>", "exec"), namespace)
            setup_manifest = json.loads(
                namespace["setup_stage_path"].read_text(encoding="utf-8")
            )
            self.assertEqual(setup_manifest["status"], "pending")
            setup_lock = namespace["acquire_colab_verification_lock"](
                "after-partial-install", source_sha, root=root
            )
            namespace["release_colab_verification_lock"](setup_lock)

            calls = 0

            def fail_chromium_launch(command, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 1:
                    return SimpleNamespace(returncode=0)
                raise subprocess.CalledProcessError(1, command)

            with patch.object(subprocess, "run", side_effect=fail_chromium_launch):
                with self.assertRaises(subprocess.CalledProcessError):
                    exec(compile(browser_source, "<chromium setup harness>", "exec"), namespace)
            browser_manifest = json.loads(
                namespace["browser_stage_path"].read_text(encoding="utf-8")
            )
            self.assertEqual(calls, 2)
            self.assertEqual(browser_manifest["status"], "pending")
            browser_lock = namespace["acquire_colab_verification_lock"](
                "after-browser-failure", source_sha, root=root
            )
            namespace["release_colab_verification_lock"](browser_lock)

    def test_setup_mutation_is_blocked_by_the_verification_lock(self):
        source_sha = "1" * 40
        setup_source = notebook_cell_source("8dd0d8092fe74a7c96281538738b07e2")
        magic = (
            'get_ipython().run_line_magic("pip", '
            '"-q install --no-deps --force-reinstall --prefix '
            '/content/quantlab-tools/uv-0.11.14 uv==0.11.14")'
        )
        setup_source = setup_source.replace(magic, 'raise AssertionError("mutation started")', 1)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            namespace = load_colab_stage_helpers(root)
            namespace.update(
                {
                    "SOURCE_REVISION": source_sha,
                    "_COLAB_STAGE_ROOT": root,
                    "_COLAB_LOCK_ROOT": root,
                }
            )
            active_lock = namespace["acquire_colab_verification_lock"](
                "active-verification", source_sha, root=root
            )
            try:
                with patch.object(
                    subprocess,
                    "run",
                    side_effect=AssertionError("mutation started"),
                ):
                    with self.assertRaisesRegex(RuntimeError, "already running"):
                        exec(
                            compile(setup_source, "<locked setup conflict harness>", "exec"),
                            namespace,
                        )
            finally:
                namespace["release_colab_verification_lock"](active_lock)

            manifest = json.loads(
                namespace["setup_stage_path"].read_text(encoding="utf-8")
            )
            self.assertEqual(manifest["status"], "pending")
            retry_lock = namespace["acquire_colab_verification_lock"](
                "retry-after-conflict", source_sha, root=root
            )
            namespace["release_colab_verification_lock"](retry_lock)

            browser_source = notebook_cell_source("d2d63d9e26d14d938bf74d785b9c3410")
            browser_lock = namespace["acquire_colab_verification_lock"](
                "active-verification", source_sha, root=root
            )
            try:
                with patch.object(
                    subprocess,
                    "run",
                    side_effect=AssertionError("mutation started"),
                ):
                    with self.assertRaisesRegex(RuntimeError, "already running"):
                        exec(
                            compile(browser_source, "<chromium lock conflict harness>", "exec"),
                            namespace,
                        )
            finally:
                namespace["release_colab_verification_lock"](browser_lock)

            browser_manifest = json.loads(
                namespace["browser_stage_path"].read_text(encoding="utf-8")
            )
            self.assertEqual(browser_manifest["status"], "pending")
            browser_retry_lock = namespace["acquire_colab_verification_lock"](
                "retry-after-browser-conflict", source_sha, root=root
            )
            namespace["release_colab_verification_lock"](browser_retry_lock)

    def test_notebook_commands_use_the_pinned_uv_executable(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
        setup = next(
            cell
            for cell in cells
            if 'UV_PREFIX = Path("/content/quantlab-tools/uv-0.11.14")' in cell
        )
        sync = next(
            cell
            for cell in cells
            if '"Locked dependencies synchronized; runtime is ready for pinned checks."' in cell
        )
        clean_runtime = notebook_cell_source("0371f3240d314d0e")
        clean_setup = notebook_cell_source("clean-runtime-setup-check-code")

        self.assertIn('[uv, "python", "install", "3.12.10"]', setup)
        self.assertIn('uv = UV_PREFIX / "local" / "bin" / "uv"', setup)
        self.assertIn("--force-reinstall --prefix /content/quantlab-tools/uv-0.11.14", setup)
        self.assertIn('[uv, "sync", "--locked"', sync)
        self.assertIn("def build_clean_runtime_setup_command(", clean_runtime)
        self.assertIn("subprocess.check_output([{str(uv_path)!r}, '--version']", clean_runtime)
        self.assertIn('uv_version.split()[:2] != ["uv", "0.11.14"]', setup)
        self.assertIn(".strip().split()[:2] == ['uv', '0.11.14']", clean_runtime)
        self.assertIn("build_clean_runtime_setup_command(", clean_setup)
        for output, expected in (
            ("uv 0.11.14 (x86_64-unknown-linux-gnu)", True),
            ("uv 0.11.14", True),
            ("uv 0.11.13 (x86_64-unknown-linux-gnu)", False),
        ):
            self.assertEqual(output.split()[:2] == ["uv", "0.11.14"], expected)
        for source in cells:
            self.assertNotRegex(source, r'(?m)^\s*\["uv",\s*"(?:run|sync)"')
            self.assertNotRegex(source, r'(?m)^\s*"uv",\s*"(?:run|sync)"')
            self.assertNotIn("check_output(['uv', '--version']", source)

    def test_focused_pytest_targets_prompt_when_environment_is_absent(self):
        source = notebook_cell_source("3b59fc543b9f4f6a")

        def run(env, answer=None):
            calls = []
            namespace = {
                "uv": "/content/quantlab-tools/uv-0.11.14/local/bin/uv",
                "run_verification_check": lambda name, command: calls.append((name, command)),
            }
            with patch.dict(os.environ, env, clear=True):
                if answer is None:
                    exec(compile(source, "<focused pytest cell>", "exec"), namespace)
                else:
                    with patch("builtins.input", return_value=answer) as prompt:
                        exec(compile(source, "<focused pytest cell>", "exec"), namespace)
                        prompt.assert_called_once_with(
                            "Focused pytest targets (paths or node IDs): "
                        )
            return calls

        def assert_targets(calls, targets):
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "focused-python-tests")
            self.assertEqual(calls[0][1][-len(targets):], targets)

        self.assertEqual(
            run({}, "tests/test_alpha.py tests/test_beta.py::test_one")[0][1][:6],
            ["/content/quantlab-tools/uv-0.11.14/local/bin/uv", "run", "--python",
             "3.12.10", "pytest", "-q"],
        )
        assert_targets(
            run({}, "tests/test_alpha.py tests/test_beta.py::test_one"),
            ["tests/test_alpha.py", "tests/test_beta.py::test_one"],
        )
        assert_targets(
            run({"QUANTLAB_FOCUSED_PYTEST": "tests/test_existing.py"}),
            ["tests/test_existing.py"],
        )

        invalid_inputs = (
            ({}, ""),
            ({}, "--collect-only"),
            ({"QUANTLAB_FOCUSED_PYTEST": "-k test"}, None),
        )
        for env, answer in invalid_inputs:
            with self.subTest(env=env, answer=answer):
                with patch.dict(os.environ, env, clear=True):
                    with patch("builtins.input", return_value=answer or ""):
                        with self.assertRaises((RuntimeError, ValueError)):
                            exec(
                                compile(source, "<focused pytest cell>", "exec"),
                                {
                                    "uv": "uv",
                                    "run_verification_check": lambda *_args: self.fail(
                                        "unsafe target ran"
                                    ),
                                },
                            )

    def test_change_based_verification_is_sha_pinned_and_keeps_release_gates(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
        sync = cells[1]
        advance = next(cell for cell in cells if "next_sha = validate_ref(" in cell)
        recorder = next(cell for cell in cells if "def record_verification_check" in cell)
        artifact_helper = next(cell for cell in cells if "def persist_artifact(source):" in cell)
        persist_evidence = next(
            cell for cell in cells if 'manifest.get("source_sha") != source_sha' in cell
        )
        verification_export = next(
            cell
            for cell in cells
            if 'quantlab-verification-evidence-{export_id}-' in cell
            and 'archive.writestr("index.json", index)' in cell
        )
        persist_evidence_instructions = next(
            cell for cell in cells if "## Persist Colab outputs" in cell
        )
        full_suite = next(cell for cell in cells if '"pytest", "--durations=20"' in cell)
        duration_review = next(
            cell for cell in cells if "## Review the serial duration profile" in cell
        )
        release_ruff = next(
            cell for cell in cells if '"release-ruff"' in cell and '"ruff", "check"' in cell
        )
        focused_tests = next(cell for cell in cells if '"focused-python-tests"' in cell)
        focused_node_tests = next(
            cell for cell in cells if '"focused-frontend-unit-tests"' in cell
        )
        focused_integration = next(cell for cell in cells if '"focused-api-integration"' in cell)
        targeted_browser = next(
            cell for cell in cells if "scripts/colab_browser_targeted.py" in cell
        )
        targeted_browser_instructions = next(
            cell for cell in cells if "## Targeted browser check" in cell
        )
        change_tier_instructions = next(
            cell for cell in cells if "## Change-based verification tiers" in cell
        )
        release_browser = next(
            cell
            for cell in cells
            if '"release-full-browser-smoke"' in cell
            and "scripts/colab_browser_smoke.py" in cell
        )
        synthetic_backtest = next(
            cell
            for cell in cells
            if '"release-synthetic-historical-backtest"' in cell
            and '"scripts/colab_workflows.py"' in cell
        )

        self.assertIn('REF = os.environ.get("QUANTLAB_REF") or input(', sync)
        self.assertIn("Enter the full 40- or 64-character commit SHA to verify:", sync)
        self.assertIn("focused `.mjs` unit tests", change_tier_instructions)
        self.assertIn("--experimental-strip-types", change_tier_instructions)
        self.assertIn("tests/test_colab_notebook_setup.py", change_tier_instructions)
        self.assertIn("tests/test_colab_verification_plan.py", change_tier_instructions)
        self.assertIn("tests/test_colab_verification_plan_git.py", change_tier_instructions)
        self.assertIn("full 40- or 64-character Git commit SHA", sync)
        self.assertIn("for invalid_ref in (", sync)
        for invalid_ref in (
            '"main"',
            '"-upload-pack=evil"',
            '"main:refs/heads/other"',
            '"main\\n--upload-pack=evil"',
        ):
            self.assertIn(invalid_ref, sync)
        self.assertIn(
            "Dependency manifests unchanged; reusing installed dependencies and Chromium.",
            advance,
        )
        self.assertIn('"pnpm-workspace.yaml"', advance)
        self.assertIn('active_checkout = globals().get("DEST")', advance)
        self.assertIn('Path("/content").glob("QuantLab*")', advance)
        self.assertIn("if len(checkouts) != 1:", advance)
        self.assertIn('globals().get("SOURCE_REVISION")', advance)
        self.assertIn('require_approved_origin(DEST)', advance)
        self.assertIn('fetch_advance_public_commit(DEST, next_sha)', advance)
        self.assertNotIn('colab_userdata', advance)
        self.assertNotIn('askpass', advance)
        self.assertEqual(advance.count('"status", "--porcelain"'), 1)
        self.assertEqual(recorder.count('"status", "--porcelain"'), 2)
        self.assertNotIn("--untracked-files=no", advance + recorder)
        self.assertLess(
            advance.index('status = run_advance_git('),
            advance.index("fetch_advance_public_commit(DEST, next_sha)"),
        )
        self.assertIn("tracked or untracked changes", recorder)
        self.assertIn("COLAB_CHECK_SOURCE_SHA={actual}", recorder)
        self.assertIn('"pytest", "--durations=20"', full_suite)
        self.assertNotIn('"release-ruff"', full_suite)
        self.assertIn("serial full-suite log", duration_review)
        self.assertIn("Keep pytest serial", duration_review)
        self.assertIn('"release-ruff"', release_ruff)
        self.assertNotIn('"pytest"', release_ruff)
        self.assertLess(cells.index(full_suite), cells.index(duration_review))
        self.assertLess(cells.index(duration_review), cells.index(release_ruff))
        self.assertIn("run_verification_check", recorder)
        self.assertIn("command = [str(argument) for argument in command]", recorder)
        log_header = recorder.index(
            'f"\\n=== {check_name} SOURCE_SHA={source_sha} COMMAND={list(command)!r} ===\\n"'
        )
        self.assertLess(log_header, recorder.index("log_file.flush()", log_header))
        self.assertLess(
            recorder.index("log_file.flush()", log_header),
            recorder.index("completed = subprocess.run(", log_header),
        )
        self.assertIn('"status": "pending"', recorder)
        self.assertIn("_RELEASE_GATE_CHECKS", recorder)
        self.assertIn("_VERIFICATION_RELEASE_GATES[source_sha]", recorder)
        self.assertIn('"release_gates": _VERIFICATION_RELEASE_GATES[source_sha]', recorder)
        self.assertIn('"skipped_checks_status": "pending"', recorder)
        self.assertIn('"macOS ARM64 acceptance"', recorder)
        self.assertIn("manifest_path", recorder)
        self.assertIn(
            'manifest_tmp_path = manifest_path.with_suffix(".json.tmp")', recorder
        )
        self.assertIn("manifest_tmp_path.write_text(", recorder)
        self.assertIn("os.replace(manifest_tmp_path, manifest_path)", recorder)
        self.assertNotIn("manifest_path.write_text(", recorder)
        self.assertIn('manifest.get("source_sha") != source_sha', persist_evidence)
        self.assertIn('archive.writestr(f"{source_sha}/{path.name}", content)', persist_evidence)
        self.assertNotIn("files.download", persist_evidence)
        self.assertIn("SHA256={archive_hash}", persist_evidence)
        self.assertIn('verification_root.glob("t087-*.json")', verification_export)
        self.assertIn("read_evidence_manifest(section_path, source_sha)", verification_export)
        self.assertIn('stage_root.glob("quantlab-stage-*.json")', verification_export)
        self.assertIn("read_evidence_manifest(stage_path, source_sha)", verification_export)
        self.assertIn(
            'records.append({"source_sha": source_sha, "file": path.name, "sha256": digest})',
            verification_export,
        )
        compile(verification_export, "colab/00_setup.ipynb#verification-export", "exec")
        self.assertIn("before the runtime ends", persist_evidence_instructions)
        self.assertIn("Colab Files pane", persist_evidence_instructions)
        self.assertLess(cells.index(artifact_helper), cells.index(persist_evidence))
        self.assertIn("QUANTLAB_FOCUSED_PYTEST", focused_tests)
        self.assertIn("QUANTLAB_FOCUSED_NODE_TESTS", focused_node_tests)
        self.assertIn('"--experimental-strip-types", "--test"', focused_node_tests)
        self.assertIn('target.endswith(".mjs")', focused_node_tests)
        self.assertIn("QUANTLAB_FOCUSED_INTEGRATION_PYTEST", focused_integration)
        self.assertIn('"focused-api-integration"', focused_integration)
        self.assertIn("run_verification_check", focused_integration)
        self.assertIn("QUANTLAB_BROWSER_SECTIONS", targeted_browser)
        self.assertIn("QUANTLAB_BROWSER_SECTION", targeted_browser)
        self.assertIn(
            'os.environ.get("QUANTLAB_BROWSER_SECTIONS", "")',
            targeted_browser,
        )
        self.assertIn(
            'os.environ.get("QUANTLAB_BROWSER_SECTION", "")',
            targeted_browser,
        )
        self.assertIn("for section in sections:", targeted_browser)
        self.assertIn(
            'f"t087-{SOURCE_REVISION}-{_VERIFICATION_RUN_ID}-{section}.json"',
            targeted_browser,
        )
        self.assertIn(
            "if section_manifest.exists() or section_manifest.is_symlink():",
            targeted_browser,
        )
        self.assertIn('"--manifest", str(section_manifest)', targeted_browser)
        compile(targeted_browser, "colab/00_setup.ipynb#targeted-browser", "exec")
        self.assertIn(
            "unknown_sections = sorted(set(sections) - expected_sections)",
            targeted_browser,
        )
        self.assertIn(
            "Set `QUANTLAB_BROWSER_SECTIONS` to a comma-separated list of changed sections",
            targeted_browser_instructions,
        )
        self.assertIn(
            "Reuse an existing static export only when compatibility with the pinned "
            "full source SHA is already established",
            targeted_browser_instructions,
        )
        self.assertIn(
            "If no compatible export is established or the export is missing, run the "
            "static build/export-validation cell in Colab at the pinned source SHA.",
            targeted_browser_instructions,
        )
        self.assertIn(
            "Do not count an incompatibility failure as a passed browser check.",
            targeted_browser_instructions,
        )
        self.assertIn(
            "seeds one verified synthetic bar for API/UI persistence and "
            "quality/fingerprint checks",
            targeted_browser_instructions,
        )
        self.assertIn(
            "render-only mocked queue/poll/result responses with nonaffirmative fixture rights",
            targeted_browser_instructions,
        )
        self.assertIn(
            "those responses do not verify a real Alpaca worker",
            targeted_browser_instructions,
        )
        self.assertIn(
            "synthetic CSV import is expected to return HTTP 503 under the "
            "missing provider-rights review and must persist no bars",
            targeted_browser_instructions,
        )
        self.assertIn("makes no external provider call", targeted_browser_instructions)
        self.assertIn("scripts/colab_browser_smoke.py", release_browser)
        self.assertIn("release-synthetic-historical-backtest", synthetic_backtest)
        preflight = next(
            cell for cell in cells if "CLEAN_RUNTIME_PREFLIGHT_SHA = clean_sha" in cell
        )
        clean_setup = next(
            cell
            for cell in cells
            if '"release-clean-runtime-setup"' in cell
            and "COLAB_CLEAN_RUNTIME_SETUP=PASS" in cell
        )
        self.assertIn(
            '"locked uv toolchain": content_root / "quantlab-tools" / "uv-0.11.14"',
            preflight,
        )
        self.assertIn("Playwright browser cache", preflight)
        self.assertIn("run_verification_check", clean_setup)
        self.assertIn("COLAB_CLEAN_RUNTIME_SETUP=PASS", clean_setup)
        clean_gate = next(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if cell.get("id") == "clean-runtime-release-gate"
        )
        self.assertIn("setup-only gate", clean_gate)
        self.assertIn("locked uv toolchain", clean_gate)
        self.assertIn("Record full-suite, Ruff, browser-smoke", clean_gate)
        self.assertIn("run the first code cell under Change-based verification tiers", clean_gate)
        clean_setup_instructions = next(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if cell.get("id") == "clean-runtime-setup-check"
        )
        self.assertIn("SHA-pinned manifest/log helpers", clean_setup_instructions)

    def test_alpaca_fixture_vertical_runs_as_a_pinned_linux_browser_check(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
        instructions = next(
            cell for cell in cells if "## Fixture-only Alpaca ingestion vertical" in cell
        )
        check = next(
            cell for cell in cells if "scripts/verify_alpaca_fixture_vertical.py" in cell
        )
        self.assertIn("deterministic mocked Alpaca response fixtures", instructions)
        self.assertIn(
            "seeds a stale three-session DuckDB/Parquet snapshot in a temporary data root",
            instructions,
        )
        self.assertIn(
            "every scope recorded by V1 is false; scopes absent from V1 remain unknown",
            instructions,
        )
        self.assertIn("bar and quality API reads must return HTTP 403", instructions)
        self.assertIn("search must omit the symbol", instructions)
        self.assertIn(
            "without provider rows, charts, or attestation details", instructions
        )
        self.assertIn(
            "Separate absent/nonaffirmative API submissions must return HTTP 503",
            instructions,
        )
        self.assertIn("verified synthetic-only demo path", instructions)
        self.assertIn(
            "Disable credential lookup before API settings load", instructions
        )
        self.assertIn(
            "abort any browser order/portfolio/target write before it reaches the API",
            instructions,
        )
        self.assertNotIn("queued API, worker, status polling", instructions)
        self.assertIn(
            "establishes no provider rights or action completeness and makes no performance claim",
            instructions,
        )
        self.assertIn('"playwright==1.63.0"', check)
        self.assertIn('"focused-alpaca-fixture-vertical"', check)
        self.assertIn("run_verification_check", check)
        self.assertIn(
            '"tests/test_quantlab_core_ledger.py::PortfolioLedgerTests::'
            'test_unverified_corporate_action_status_is_rejected"',
            check,
        )
        self.assertIn(
            '"tests/test_quantlab_core_portfolio_inputs.py::'
            'test_average_daily_dollar_volume_requires_verified_actions_in_window"',
            check,
        )
        self.assertIn(
            '"tests/test_quantlab_core_market_data.py::MarketDataTests::'
            'test_alpaca_incomplete_action_snapshot_is_blocked_from_backtest"',
            check,
        )
        self.assertIn(
            '"apps/api/tests/test_api.py::ApiTest::'
            'test_backtest_api_rejects_incomplete_corporate_action_snapshot"',
            check,
        )
        self.assertIn(
            '"apps/api/tests/test_api.py::ApiTest::'
            'test_alpaca_ingestion_requires_valid_review_and_credentials_before_queueing"',
            check,
        )
        for node_id in (
            "tests/test_quantlab_core_features.py::PointInTimeFeaturesTests::"
            "test_raw_features_reject_unverified_action_snapshot",
            "tests/test_quantlab_core_covariance.py::"
            "test_unverified_snapshot_blocks_covariance_for_raw_and_adjusted_prices",
            "tests/test_quantlab_core_ingestion.py::"
            "test_alpaca_action_without_matching_bar_preserves_existing_snapshot",
            "tests/test_quantlab_core_ingestion.py::"
            "test_invalid_alpaca_actions_preserve_existing_snapshot",
            "tests/test_quantlab_core_market_data.py::MarketDataTests::"
            "test_alpaca_uses_new_york_midnight_for_standard_and_daylight_sessions",
            "tests/test_quantlab_core_market_data.py::MarketDataTests::"
            "test_alpaca_rejects_non_midnight_bar_that_crosses_new_york_date",
        ):
            self.assertIn(f'"{node_id}"', check)
        self.assertIn('"t021-action-sensitive-consumer-tests"', check)
        self.assertIn('"pytest", "-q", *t021_consumer_test_nodes', check)
        runner = NOTEBOOK.parents[1] / "scripts" / "verify_alpaca_fixture_vertical.py"
        tree = ast.parse(runner.read_text(encoding="utf-8"))
        forbidden_env = next(
            ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "FORBIDDEN_ENV"
                for target in node.targets
            )
        )
        self.assertEqual(
            forbidden_env,
            (
                "TIINGO_API_TOKEN",
                "TIINGO_RIGHTS_REVIEW_JSON",
                "ALPACA_PAPER_API_KEY",
                "ALPACA_PAPER_SECRET_KEY",
                "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON",
            ),
        )
        nonaffirmative_review = next(
            ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name)
                and target.id == "NONAFFIRMATIVE_TEST_REVIEW"
                for target in node.targets
            )
        )
        self.assertEqual(nonaffirmative_review["provider"], "Alpaca")
        self.assertIn("fixture-only", nonaffirmative_review["plan_tier"])
        self.assertIn("no rights claim", nonaffirmative_review["plan_tier"])
        self.assertEqual(
            (
                nonaffirmative_review["local_retention_allowed"],
                nonaffirmative_review["derived_artifacts_allowed"],
                nonaffirmative_review["cloud_processing_allowed"],
            ),
            (False, False, False),
        )
        runner_strings = {
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        self.assertIn(
            "provider review must permit persistent market-data retention",
            runner_strings,
        )
        source = runner.read_text(encoding="utf-8")
        runner_contract = (
            # The fixture runner paginates every raw, adjusted, and action response.
            '("/v2/stocks/SPY/bars", "bars-page-2")',
            '("/v2/stocks/SPY/bars", "adjusted-page-2")',
            '("/v1/corporate-actions", "actions-page-2")',
            'query.get("page_token") != ([expected_token] if expected_token else None)',
            'query.get("start") != [f"{START.isoformat()}T00:00:00Z"]',
            'query.get("end") != [f"{END.isoformat()}T23:59:59Z"]',
            'query.get("adjustment") != [expected_adjustment]',
            'query.get("data_quality") != ["complete"]',
            '"QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS": "1"',
            'len(fixture_calls) != len(expected_requests)',
            # Rejected requests cover absent and explicitly nonaffirmative reviews.
            'assert_no_job_and_provider_call("no_review")',
            '"nonaffirmative_review"',
            'if response.status != 503:',
            'if job_response.status != 404:',
            'if fixture_calls:',
            # Low-level all-false fixture values remain local to storage and are hidden by APIs/UI.
            'rights_review_json=NONAFFIRMATIVE_TEST_REVIEW_JSON',
            'bar.rights_review_json != NONAFFIRMATIVE_TEST_REVIEW_JSON',
            '!= [NONAFFIRMATIVE_TEST_REVIEW_JSON]',
            'nonaffirmative_response.status != 403',
            'nonaffirmative_quality_response.status != 403',
            'search_response.json() != []',
            'bar_rows(nonaffirmative_persisted) != expected_rows',
            'parquet_bar_rows(nonaffirmative_parquet) != expected_rows',
            'persisted_event_rows != expected_event_rows',
            'parquet_event_rows(nonaffirmative_parquet)',
            'nonaffirmative_fingerprint = input_bars_sha256(',
            'nonaffirmative_parquet_fingerprint = input_bars_sha256(',
            'nonaffirmative_parquet_fingerprint',
            '"nonaffirmative_fixture_snapshot_sha256"',
            'gated_read_info.value.status != 403',
            'LOCAL_VISUALIZATION_DENIAL = "market-data review does not affirm local visualization"',
            '{"detail": LOCAL_VISUALIZATION_DENIAL}',
            'rights_alert.inner_text() != LOCAL_VISUALIZATION_DENIAL',
            'section.locator(".chart-wrap").count()',
            'table", name=DAILY_BAR_TABLE_CAPTION',
            # Full-range replacement removes the omitted Jan 2 bar and its stale action.
            'event.event_id == STALE_ACTION_ID',
            'cleared_fixture = store.get_daily("SPY", START, END)',
            'is_verified_synthetic_bar(bar)',
            'input_bars_sha256(parquet_bars)',
            'assert_synthetic_quality_report(',
            'bar.get("synthetic_provenance_json")',
            'synthetic_ui_rows != expected_ui_daily_rows(bar_rows(persisted))',
            # Unattested legacy QQQ remains unknown in storage and blocked at read APIs.
            'legacy_persisted[0].corporate_actions_status != "unknown"',
            'legacy_parquet.get_column(',
            'legacy_api_response.status != 403',
            'legacy_quality_response.status != 403',
            # Snapshot status, fingerprint, and target-write absence are explicit runner checks.
            'bar.corporate_actions_status != "snapshot"',
            '"verified": len(SESSIONS)',
            '"snapshot_sha256": persisted_fingerprint',
            'if quality.get(name) != value',
            'observations["snapshot_sha256"] = assert_synthetic_quality_report(',
            'quality, fingerprint',
            'SHA-256 fingerprint of bars currently stored in the ',
            'if request.method in {"POST", "PUT", "PATCH", "DELETE"}:',
            'for part in ("order", "portfolio", "target")',
            'page.route("**/api/**", guard_target_write)',
            'route.abort()',
            'route.continue_()',
            'if target_writes:',
            'ALPACA_FIXTURE_HTTP_CALLS=',
        )
        for expected in runner_contract:
            with self.subTest(runner_contract=expected):
                self.assertIn(expected, source)
        self.assertIn('"next_page_token": "bars-page-2"', source)
        self.assertIn('"forward_splits": [forward_split]', source)
        self.assertIn('"quantlab_core.market_data.urlopen"', source)
        self.assertIn(
            'with patch("app.main.get_credential", return_value=None)',
            source,
        )

    def test_alpaca_training_inference_vertical_is_pinned_and_fixture_only(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
        instructions = next(
            cell
            for cell in cells
            if "## Fixture-only Alpaca-shaped training, import, and inference vertical" in cell
        )
        check = next(
            cell for cell in cells if '"alpaca-training-inference-vertical"' in cell
        )
        self.assertIn("inference fixture begins after the holdout", instructions)
        self.assertIn("makes no Alpaca API request", instructions)
        self.assertIn("not a rights review", instructions)
        self.assertIn(
            "no strategies, backtests, portfolio targets, or paper accounts",
            instructions,
        )
        self.assertIn(
            "apps/api/tests/test_api.py::ApiTest::test_generated_alpaca_fixture_trains_registers_and_imports_unverified",
            check,
        )
        self.assertIn("run_verification_check", check)

    def test_alpaca_fixture_runner_maps_actions_by_effective_date(self):
        runner_path = NOTEBOOK.parents[1] / "scripts" / "verify_alpaca_fixture_vertical.py"
        spec = importlib.util.spec_from_file_location("alpaca_fixture_vertical", runner_path)
        assert spec is not None and spec.loader is not None
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        responses = runner.provider_fixtures()
        actions = {
            record["id"]: record
            for response in responses[4:]
            for records in response.payload["corporate_actions"].values()
            for record in records
        }
        self.assertEqual(
            (
                actions["00000000-0000-0000-0000-000000000021"]["process_date"],
                actions["00000000-0000-0000-0000-000000000021"]["ex_date"],
            ),
            ("2023-12-29", runner.SESSION.isoformat()),
        )
        self.assertEqual(
            (
                actions["00000000-0000-0000-0000-000000000024"]["process_date"],
                actions["00000000-0000-0000-0000-000000000024"]["ex_date"],
            ),
            (runner.END.isoformat(), "2024-01-05"),
        )

        from quantlab_core import AlpacaMarketDataProvider

        with patch("quantlab_core.market_data.urlopen", side_effect=responses):
            bars = AlpacaMarketDataProvider("fixture-key", "fixture-secret").get_daily(
                "SPY", runner.START, runner.END
            )
        self.assertEqual(
            [(bar.session, bar.dividend_cash, bar.split_factor) for bar in bars],
            [
                (runner.SESSION, 0.3, 0.25),
                (runner.END, 0.0, 2.0),
            ],
        )
        self.assertEqual(
            [(bar.adjusted_close, bar.adjusted_volume) for bar in bars],
            [(91.0, 21.0), (92.0, 22.0)],
        )
        self.assertTrue(
            all(
                bar.license
                == "Alpaca historical bars feed=iex; adjustment=all; rights unverified"
                for bar in bars
            )
        )

    def test_verification_evidence_index_is_written_before_zip_closes(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        persist = next(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if 'manifest.get("source_sha") != source_sha' in "".join(cell.get("source", []))
        )
        tree = ast.parse(persist)
        archive_context = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.With)
            and any(
                isinstance(item.context_expr, ast.Call)
                and isinstance(item.context_expr.func, ast.Attribute)
                and item.context_expr.func.attr == "ZipFile"
                for item in node.items
            )
        )
        index_write = next(
            node
            for node in ast.walk(archive_context)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "archive"
            and node.func.attr == "writestr"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "index.json"
        )
        self.assertIsNotNone(index_write)

    def test_change_plan_cell_uses_full_base_sha_and_records_pinned_source(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
        plan = next(cell for cell in cells if "scripts/colab_verification_plan.py" in cell)

        self.assertIn('os.environ.get("QUANTLAB_BASE_SHA", "")', plan)
        self.assertIn('"change-based-plan"', plan)
        self.assertIn("run_verification_check", plan)
        self.assertIn('"--base-sha", base_sha', plan)

    def test_public_sync_has_no_colab_secret_access_and_uses_fixed_origin(self):
        sync = notebook_cell_source("acae54e37e7d407bbb7b55eff062a284")
        advance = notebook_cell_source("a1f58cdbff034a5f")
        for cell in (sync, advance):
            tree = ast.parse(cell)
            self.assertFalse(
                any(
                    isinstance(node, (ast.Import, ast.ImportFrom))
                    and "google.colab" in ast.unparse(node)
                    for node in ast.walk(tree)
                )
            )
            self.assertNotIn("QUANTLAB_GITHUB_TOKEN", cell)
            self.assertNotIn("userdata.get", cell)
            self.assertNotIn("askpass =", cell)
        self.assertIn(
            'ANONYMOUS_GIT_ORIGIN = "https://github.com/brendonwang/QuantLab.git"',
            sync,
        )
        self.assertIn(
            '["git", "clone", "--no-checkout", ANONYMOUS_GIT_ORIGIN', sync
        )
        self.assertIn('"fetch", "--quiet", "origin", source_sha', sync)
        self.assertIn("fetch_advance_public_commit(DEST, next_sha)", advance)
        self.assertIn("resolved_sha != source_sha", sync)
        self.assertIn("resolved_sha != next_sha", advance)

    def test_anonymous_git_runner_sanitizes_environment_and_overrides_credentials(self):
        sources = (
            notebook_cell_source("acae54e37e7d407bbb7b55eff062a284"),
            notebook_cell_source("a1f58cdbff034a5f"),
        )
        inherited = {
            "PATH": "/opt/test/bin",
            "SSL_CERT_FILE": "/tmp/test-ca.pem",
            "CURL_CA_BUNDLE": "/tmp/test-curl-ca.pem",
            "HTTPS_PROXY": "https://proxy.invalid:8443",
            "NO_PROXY": "github.com",
            "GITHUB_TOKEN": "synthetic-token-canary",
            "GH_TOKEN": "synthetic-gh-token-canary",
            "ALPACA_API_KEY": "synthetic-alpaca-key-canary",
            "ALPACA_SECRET_KEY": "synthetic-alpaca-secret-canary",
            "AWS_ACCESS_KEY_ID": "synthetic-aws-key-canary",
            "AWS_SECRET_ACCESS_KEY": "synthetic-aws-secret-canary",
            "AWS_SESSION_TOKEN": "synthetic-aws-session-canary",
            "OPENAI_API_KEY": "synthetic-openai-key-canary",
            "POLYGON_API_KEY": "synthetic-polygon-key-canary",
            "GIT_DIR": "/tmp/attacker/.git",
            "GIT_WORK_TREE": "/tmp/attacker",
            "GIT_COMMON_DIR": "/tmp/attacker/.git",
            "GIT_INDEX_FILE": "/tmp/attacker/index",
            "GIT_OBJECT_DIRECTORY": "/tmp/attacker/objects",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": "/tmp/attacker/alt-objects",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.extraHeader",
            "GIT_CONFIG_VALUE_0": "Authorization: Basic synthetic-header-canary",
            "GIT_CONFIG_PARAMETERS": "credential.helper=synthetic-helper-canary",
            "GIT_TRACE": "synthetic-trace-canary",
            "GIT_TRACE_CURL": "synthetic-curl-trace-canary",
            "GIT_CURL_VERBOSE": "1",
            "GIT_ASKPASS": "/tmp/synthetic-askpass-canary",
            "SSH_ASKPASS": "/tmp/synthetic-ssh-askpass-canary",
            "SSH_AUTH_SOCK": "/tmp/synthetic-ssh-agent-canary",
            "HOME": "/tmp/synthetic-home-canary",
            "XDG_CONFIG_HOME": "/tmp/synthetic-xdg-canary",
        }
        preserved = {
            name: inherited[name]
            for name in ("PATH", "SSL_CERT_FILE", "CURL_CA_BUNDLE", "HTTPS_PROXY", "NO_PROXY")
        }
        expected_sha = "a" * 40
        configs = []

        for source in sources:
            tree = ast.parse(source)
            config = next(
                ast.literal_eval(node.value)
                for node in tree.body
                if isinstance(node, ast.Assign)
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "ANONYMOUS_GIT_CONFIG"
            )
            configs.append(config)
            calls = []

            def run(command, **kwargs):
                calls.append((command, kwargs))
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            stub = SimpleNamespace(run=run)
            environment_name, runner_name = (
                ("anonymous_git_environment", "run_anonymous_git")
                if source is sources[0]
                else ("advance_anonymous_git_environment", "run_advance_anonymous_git")
            )
            namespace = load_notebook_functions(
                source,
                {environment_name, runner_name},
                {"ANONYMOUS_GIT_CONFIG": config, "os": os, "sp": stub, "subprocess": stub},
            )
            with patch.dict(os.environ, inherited, clear=True):
                result = namespace[runner_name](
                    ["git", "fetch", "--quiet", "origin", expected_sha],
                    cwd="/tmp/QuantLab",
                )

            self.assertEqual(result.returncode, 0)
            self.assertEqual(len(calls), 1)
            command, kwargs = calls[0]
            self.assertEqual(
                command, ["git", *config, "fetch", "--quiet", "origin", expected_sha]
            )
            self.assertEqual(kwargs["cwd"], "/tmp/QuantLab")
            self.assertTrue(kwargs["capture_output"])
            self.assertTrue(kwargs["text"])
            self.assertEqual(
                kwargs["env"],
                {
                    **preserved,
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": "/dev/null",
                    "GIT_TERMINAL_PROMPT": "0",
                    "GIT_ALLOW_PROTOCOL": "https",
                },
            )
            for value in inherited.values():
                if "canary" in value:
                    self.assertNotIn(value, kwargs["env"].values())
            for setting in (
                "credential.helper=",
                "credential.https://github.com.helper=",
                "credential.https://github.com/brendonwang/QuantLab.git.helper=",
                "http.extraHeader=",
                "http.https://github.com/.extraheader=",
                "http.https://github.com/brendonwang/QuantLab.git.extraheader=",
                "core.askPass=",
                "http.followRedirects=false",
            ):
                self.assertIn(setting, command)

        self.assertEqual(configs[0], configs[1])

    def test_public_sync_success_mismatch_failure_and_clean_guard(self):
        sync = notebook_cell_source("acae54e37e7d407bbb7b55eff062a284")
        tree = ast.parse(sync)
        assignments = {
            node.targets[0].id: ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in {"ANONYMOUS_GIT_CONFIG", "ANONYMOUS_GIT_ORIGIN"}
        }
        names = {
            "anonymous_git_environment", "run_anonymous_git", "classify_git_error",
            "run_git_safely", "require_fresh_destination", "sync_public_checkout",
        }
        expected_sha = "a" * 40
        config = assignments["ANONYMOUS_GIT_CONFIG"]
        origin = assignments["ANONYMOUS_GIT_ORIGIN"]
        inherited = {
            "PATH": "/usr/bin",
            "GITHUB_TOKEN": "synthetic-token-canary",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.extraHeader",
            "GIT_CONFIG_VALUE_0": "synthetic-header-canary",
            "GIT_TRACE": "synthetic-trace-canary",
            "GIT_CURL_VERBOSE": "1",
        }

        def make_harness(results=None, *, on_run=None):
            calls = []

            def run(command, **kwargs):
                calls.append((command, kwargs))
                if on_run is not None:
                    return on_run(command, kwargs)
                return results.pop(0)

            namespace = load_notebook_functions(
                sync,
                names,
                {**assignments, "Path": Path, "os": os, "re": re,
                 "subprocess": SimpleNamespace(run=run)},
            )
            return namespace, calls

        def assert_sanitized(calls):
            for _, kwargs in calls:
                child_env = kwargs["env"]
                for key in inherited:
                    if key != "PATH":
                        self.assertNotIn(key, child_env)
                self.assertEqual(child_env["GIT_TERMINAL_PROMPT"], "0")
                self.assertEqual(child_env["GIT_ALLOW_PROTOCOL"], "https")

        success = [
            SimpleNamespace(returncode=0, stdout="", stderr="") for _ in range(3)
        ] + [SimpleNamespace(returncode=0, stdout=expected_sha + "\n", stderr="")]
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, inherited, clear=True),
        ):
            destination = Path(temporary) / "QuantLab"
            helpers, calls = make_harness(success)
            self.assertEqual(
                helpers["sync_public_checkout"](destination, expected_sha), expected_sha
            )
            self.assertEqual(len(calls), 4)
            prefix = ["git", *config]
            self.assertEqual(
                [call[0][len(prefix):] for call in calls],
                [
                    ["clone", "--no-checkout", origin, str(destination)],
                    ["-C", str(destination), "fetch", "--quiet", "origin", expected_sha],
                    ["-C", str(destination), "checkout", "--detach", "FETCH_HEAD"],
                    ["-C", str(destination), "rev-parse", "HEAD"],
                ],
            )
            assert_sanitized(calls)

            mismatch = [
                SimpleNamespace(returncode=0, stdout="", stderr="") for _ in range(3)
            ] + [SimpleNamespace(returncode=0, stdout="b" * 40 + "\n", stderr="")]
            helpers, _ = make_harness(mismatch)
            with self.assertRaisesRegex(
                RuntimeError, "does not match the requested full commit SHA"
            ):
                helpers["sync_public_checkout"](destination, expected_sha)

            secret = "synthetic-error-secret-canary"
            failure = [SimpleNamespace(returncode=128, stdout=secret, stderr=f"fatal: {secret}")]
            helpers, calls = make_harness(failure)
            with self.assertRaises(RuntimeError) as raised:
                helpers["sync_public_checkout"](destination, expected_sha)
            self.assertIn("diagnostics were suppressed", str(raised.exception))
            self.assertNotIn(secret, str(raised.exception))
            self.assertNotIn("fatal:", str(raised.exception))
            assert_sanitized(calls)

            (Path(temporary) / "Existing").mkdir()
            helpers, calls = make_harness([])
            with self.assertRaisesRegex(RuntimeError, "destination already exists"):
                helpers["sync_public_checkout"](Path(temporary) / "Existing", expected_sha)
            self.assertEqual(calls, [])

            partial_destination = Path(temporary) / "Partial"

            def fail_after_partial_clone(command, _kwargs):
                subcommand = command[len(prefix):]
                self.assertEqual(subcommand[0], "clone")
                Path(subcommand[-1]).mkdir()
                return SimpleNamespace(
                    returncode=128,
                    stdout="synthetic partial-clone stdout",
                    stderr="synthetic partial-clone stderr",
                )

            helpers, calls = make_harness(on_run=fail_after_partial_clone)
            with self.assertRaisesRegex(RuntimeError, "diagnostics were suppressed"):
                helpers["sync_public_checkout"](partial_destination, expected_sha)
            self.assertTrue(partial_destination.is_dir())
            with self.assertRaisesRegex(RuntimeError, "destination already exists"):
                helpers["sync_public_checkout"](partial_destination, expected_sha)
            self.assertEqual(len(calls), 1)

    def test_active_advance_fetches_only_origin_sha_and_suppresses_failure(self):
        advance = notebook_cell_source("a1f58cdbff034a5f")
        tree = ast.parse(advance)
        constants = {
            node.targets[0].id: ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in {"ANONYMOUS_GIT_CONFIG", "ANONYMOUS_GIT_ORIGIN"}
        }
        calls = []
        results = [SimpleNamespace(returncode=0, stdout="sensitive", stderr="sensitive")]

        def run(command, **kwargs):
            calls.append((command, kwargs))
            return results.pop(0)

        stub = SimpleNamespace(run=run)
        helpers = load_notebook_functions(
            advance,
            {"advance_anonymous_git_environment", "run_advance_anonymous_git",
             "fetch_advance_public_commit"},
            {**constants, "os": os, "sp": stub},
        )
        source_sha = "c" * 40
        ambient = {
            "PATH": "/usr/bin",
            "GIT_DIR": "/tmp/attacker/.git",
            "GIT_INDEX_FILE": "/tmp/attacker/index",
            "ALPACA_API_KEY": "synthetic-provider-key",
            "SSH_AUTH_SOCK": "/tmp/agent.sock",
        }
        with patch.dict(os.environ, ambient, clear=True):
            helpers["fetch_advance_public_commit"](Path("/content/QuantLab"), source_sha)

        prefix = ["git", *constants["ANONYMOUS_GIT_CONFIG"]]
        self.assertEqual(len(calls), 1)
        command, kwargs = calls[0]
        self.assertEqual(
            command[len(prefix):],
            ["-C", "/content/QuantLab", "fetch", "--quiet", "origin", source_sha],
        )
        self.assertEqual(kwargs["env"]["GIT_ALLOW_PROTOCOL"], "https")
        for name in ("GIT_DIR", "GIT_INDEX_FILE", "ALPACA_API_KEY", "SSH_AUTH_SOCK"):
            self.assertNotIn(name, kwargs["env"])
        self.assertIn("require_approved_origin(DEST)", advance)
        self.assertIn("fetch_advance_public_commit(DEST, next_sha)", advance)

        results.append(
            SimpleNamespace(returncode=128, stdout="stdout-canary", stderr="stderr-canary")
        )
        with patch.dict(os.environ, ambient, clear=True):
            with self.assertRaisesRegex(RuntimeError, "diagnostics were suppressed") as raised:
                helpers["fetch_advance_public_commit"](Path("/content/QuantLab"), source_sha)
        self.assertNotIn("stdout-canary", str(raised.exception))
        self.assertNotIn("stderr-canary", str(raised.exception))
        self.assertIn("restore_previous_checkout(DEST, previous_sha)", advance)
        self.assertIn("release_colab_verification_lock(checkout_lock)", advance)

    def test_advance_survives_kernel_restart_after_recorder_helpers_run(self):
        recorder = notebook_cell_source("0371f3240d314d0e")
        advance = notebook_cell_source("a1f58cdbff034a5f")
        config = next(
            ast.literal_eval(node.value)
            for node in ast.parse(advance).body
            if isinstance(node, ast.Assign)
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "ANONYMOUS_GIT_CONFIG"
        )
        previous_sha = "a" * 40
        next_sha = "b" * 40
        origin = "https://github.com/brendonwang/QuantLab.git"
        malicious_env = {
            "PATH": "/usr/bin",
            "SSL_CERT_FILE": "/tmp/test-ca.pem",
            "HTTPS_PROXY": "https://proxy.invalid:8443",
            "GITHUB_TOKEN": "synthetic-token-canary",
            "GIT_DIR": "/tmp/attacker/.git",
            "GIT_WORK_TREE": "/tmp/attacker",
            "GIT_COMMON_DIR": "/tmp/attacker/.git",
            "GIT_INDEX_FILE": "/tmp/attacker/index",
            "GIT_OBJECT_DIRECTORY": "/tmp/attacker/objects",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": "/tmp/attacker/alternate",
            "ALPACA_API_KEY": "synthetic-alpaca-canary",
            "AWS_SECRET_ACCESS_KEY": "synthetic-aws-canary",
            "OPENAI_API_KEY": "synthetic-openai-canary",
            "SSH_AUTH_SOCK": "/tmp/agent.sock",
        }

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "content"
            repository = root / "QuantLab"
            (repository / "scripts").mkdir(parents=True)
            (repository / "scripts/colab_notebook_source.py").write_text(
                "def verify_notebook_source(destination, source_sha, *, also_executed=()):\n"
                "    return {'path': 'colab/00_setup.ipynb', 'source_sha': source_sha}\n",
                encoding="utf-8",
            )
            real_path = Path

            class PathFactoryMeta(type):
                def __instancecheck__(cls, instance):
                    return isinstance(instance, real_path)

            class ColabPath(metaclass=PathFactoryMeta):
                def __new__(cls, *parts):
                    mapped = []
                    for part in parts:
                        value = str(part)
                        if value == "/content":
                            mapped.append(root)
                        elif value.startswith("/content/"):
                            mapped.append(root / value[len("/content/"):])
                        else:
                            mapped.append(part)
                    return real_path(*mapped)

            recorder_namespace = {
                "__name__": "__main__",
                "Path": ColabPath,
                "datetime": datetime,
                "json": json,
                "os": os,
                "re": re,
                "subprocess": subprocess,
                "time": __import__("time"),
                "timezone": timezone,
                "uuid": uuid,
            }
            with (
                patch("pathlib.Path", ColabPath),
                patch.dict(os.environ, malicious_env, clear=True),
            ):
                exec(
                    compile(recorder, "<verification recorder restart>", "exec"),
                    recorder_namespace,
                )
                self.assertNotIn("run_anonymous_git", recorder_namespace)
                self.assertNotIn("fetch_public_commit", recorder_namespace)
                self.assertNotIn("ANONYMOUS_GIT_ORIGIN", recorder_namespace)
                calls = []
                head_reads = iter((previous_sha, next_sha))
                config_prefix = ["git", *config]

                def git_run(command, **kwargs):
                    self.assertEqual(command[:len(config_prefix)], config_prefix)
                    child_env = kwargs["env"]
                    self.assertEqual(child_env["GIT_TERMINAL_PROMPT"], "0")
                    self.assertEqual(child_env["GIT_ALLOW_PROTOCOL"], "https")
                    for name in (
                        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                        "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                        "GITHUB_TOKEN", "ALPACA_API_KEY", "AWS_SECRET_ACCESS_KEY",
                        "OPENAI_API_KEY", "SSH_AUTH_SOCK",
                    ):
                        self.assertNotIn(name, child_env)
                    subcommand = command[len(config_prefix):]
                    calls.append((subcommand, kwargs))
                    if subcommand == ["rev-parse", "--show-toplevel"]:
                        return SimpleNamespace(
                            returncode=0, stdout=str(kwargs["cwd"]), stderr=""
                        )
                    if subcommand in (
                        ["config", "--get-all", "remote.origin.url"],
                        ["remote", "get-url", "--all", "origin"],
                    ):
                        return SimpleNamespace(
                            returncode=0, stdout=f"{origin}\n", stderr=""
                        )
                    if subcommand == ["rev-parse", "HEAD"]:
                        return SimpleNamespace(returncode=0, stdout=next(head_reads), stderr="")
                    if subcommand == ["status", "--porcelain"]:
                        return SimpleNamespace(returncode=0, stdout="", stderr="")
                    if subcommand == [
                        "-C", str(repository), "fetch", "--quiet", "origin", next_sha
                    ]:
                        return SimpleNamespace(returncode=0, stdout="", stderr="")
                    if subcommand == ["rev-parse", "FETCH_HEAD"]:
                        return SimpleNamespace(returncode=0, stdout=next_sha, stderr="")
                    if subcommand[:2] == ["diff", "--name-only"]:
                        return SimpleNamespace(returncode=0, stdout="", stderr="")
                    if subcommand == ["checkout", "--detach", next_sha]:
                        return SimpleNamespace(returncode=0, stdout="", stderr="")
                    self.fail(f"Unexpected mocked Git command: {subcommand!r}")

                recorder_namespace["input"] = lambda _prompt: next_sha
                with (
                    patch.object(subprocess, "run", side_effect=git_run),
                    patch.object(os, "chdir"),
                ):
                    exec(
                        compile(advance, "<active checkout after restart>", "exec"),
                        recorder_namespace,
                    )

            self.assertEqual(recorder_namespace["SOURCE_REVISION"], next_sha)
            self.assertTrue(calls)
            self.assertEqual(
                next(
                    command for command, _ in calls
                    if command and command[0] == "-C" and "fetch" in command
                ),
                ["-C", str(repository), "fetch", "--quiet", "origin", next_sha],
            )
            stage = json.loads(
                recorder_namespace["advance_stage_path"].read_text(encoding="utf-8")
            )
            self.assertEqual(stage["status"], "passed")
            self.assertEqual(stage["source_sha"], previous_sha)
            self.assertEqual(stage["evidence"]["requested_source_sha"], next_sha)
            self.assertEqual(stage["evidence"]["resulting_source_sha"], next_sha)

    def test_source_sync_classifies_git_errors_without_exposing_diagnostics(self):
        sync = notebook_cell_source("acae54e37e7d407bbb7b55eff062a284")
        functions = {
            node.name: node
            for node in ast.walk(ast.parse(sync))
            if isinstance(node, ast.FunctionDef)
        }
        function_module = ast.Module(
            body=[functions[name] for name in ("classify_git_error", "run_git_safely")],
            type_ignores=[],
        )
        namespace = {"run_anonymous_git": None}
        exec(compile(function_module, "<source-sync safety harness>", "exec"), namespace)
        cases = (
            ("could not resolve host api.canary.invalid", "network/DNS"),
            ("Authentication failed for https://canary.invalid/repo", "auth/permission"),
            ("fatal: could not read Password for https://canary.invalid/repo", "auth/permission"),
            ("fatal: unable to access https://canary.invalid/repo: HTTP 403", "auth/permission"),
            ("remote: Repository not found.", "repo/ref/access"),
            ("couldn't find remote ref canary-sha", "missing repo/ref"),
            ("fatal: unexpected canary diagnostic", "other"),
        )

        for diagnostic, category in cases:
            secret = "synthetic-token-canary"
            diagnostic = f"{diagnostic}; token={secret}; header=synthetic-header-canary"
            namespace["run_anonymous_git"] = lambda *_args, message=diagnostic: SimpleNamespace(
                returncode=128, stderr=message
            )
            with self.subTest(category=category):
                with self.assertRaises(RuntimeError) as raised:
                    namespace["run_git_safely"](["git", "clone"], "clone")
                message = str(raised.exception)
                self.assertIn(f"category: {category}", message)
                self.assertIn("diagnostics were suppressed", message)
                self.assertNotIn(diagnostic, message)
                self.assertNotIn("https://", message)
                self.assertNotIn("canary.invalid", message)
                self.assertNotIn(secret, message)
                self.assertNotIn("synthetic-header-canary", message)

    def test_source_sync_prompts_for_ref_only_when_environment_override_is_empty(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        sync = "".join(notebook["cells"][1].get("source", []))
        markdown = "".join(notebook["cells"][0].get("source", []))

        self.assertIn('os.environ.get("QUANTLAB_REF") or input(', sync)
        self.assertIn('"Enter the full 40- or 64-character commit SHA to verify: "', sync)
        self.assertIn(").strip()", sync)
        self.assertLess(sync.index('REF = os.environ.get('), sync.index('REF = validate_ref(REF)'))
        self.assertIn('full 40- or 64-character Git commit SHA', sync)
        self.assertIn('enter it at the prompt when the variable is empty', markdown)

    def test_source_sync_clears_stale_revision_before_any_failure(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        sync = "".join(notebook["cells"][1].get("source", []))

        clear_revision = 'globals().pop("SOURCE_REVISION", None)'
        clear_environment = 'os.environ.pop("QUANTLAB_SOURCE_REVISION", None)'
        requested_ref = 'REF = os.environ.get("QUANTLAB_REF")'
        self.assertLess(sync.index(clear_revision), sync.index(requested_ref))
        self.assertLess(sync.index(clear_environment), sync.index(requested_ref))
        self.assertLess(sync.index(clear_revision), sync.index("DEST = Path("))

    def test_active_checkout_advance_reconciles_pnpm_in_ci_mode(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        advance = next(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if cell.get("id") == "a1f58cdbff034a5f"
        )

        self.assertIn('frontend_env = os.environ.copy()', advance)
        self.assertIn('frontend_env["CI"] = "true"', advance)
        self.assertRegex(
            advance,
            r'\["pnpm", "install", "--frozen-lockfile"\],\n\s+'
            r'cwd=DEST, check=True, env=frontend_env,',
        )
        compile(advance, str(NOTEBOOK), "exec")

    def test_failed_active_checkout_advance_restores_previous_sha(self):
        advance = notebook_cell_source("a1f58cdbff034a5f")
        tree = ast.parse(advance)
        config = next(
            ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "ANONYMOUS_GIT_CONFIG"
        )
        source_sha = "a" * 40
        calls = []
        revisions = iter(("b" * 40, source_sha))

        def run(command, **kwargs):
            calls.append((command, kwargs))
            subcommand = command[len(["git", *config]):]
            if subcommand == ["rev-parse", "HEAD"]:
                return SimpleNamespace(returncode=0, stdout=next(revisions), stderr="")
            if subcommand == ["checkout", "--detach", source_sha]:
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            self.fail(f"Unexpected recovery command: {subcommand!r}")

        stub = SimpleNamespace(run=run)
        helpers = load_notebook_functions(
            advance,
            {"advance_anonymous_git_environment", "run_advance_anonymous_git",
             "restore_previous_checkout"},
            {"ANONYMOUS_GIT_CONFIG": config, "Path": Path, "os": os,
             "re": re, "sp": stub},
        )
        ambient = {
            "PATH": "/usr/bin",
            "GIT_DIR": "/tmp/attacker/.git",
            "GIT_WORK_TREE": "/tmp/attacker",
            "GIT_COMMON_DIR": "/tmp/attacker/.git",
            "AWS_SECRET_ACCESS_KEY": "synthetic-aws-canary",
            "SSH_AUTH_SOCK": "/tmp/agent.sock",
        }
        with patch.dict(os.environ, ambient, clear=True):
            helpers["restore_previous_checkout"](Path("/tmp/QuantLab"), source_sha)

        prefix = ["git", *config]
        self.assertEqual(
            [call[0][len(prefix):] for call in calls],
            [
                ["rev-parse", "HEAD"],
                ["checkout", "--detach", source_sha],
                ["rev-parse", "HEAD"],
            ],
        )
        for _, kwargs in calls:
            self.assertEqual(kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")
            self.assertEqual(kwargs["env"]["GIT_ALLOW_PROTOCOL"], "https")
            for name in (
                "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR",
                "AWS_SECRET_ACCESS_KEY", "SSH_AUTH_SOCK",
            ):
                self.assertNotIn(name, kwargs["env"])
        self.assertIn("except BaseException:", advance)
        self.assertIn("restore_previous_checkout(DEST, previous_sha)", advance)
        self.assertLess(
            advance.index("restore_previous_checkout(DEST, previous_sha)"),
            advance.index("finally:\n    release_colab_verification_lock"),
        )
        self.assertIn("DEPENDENCY_RECONCILIATION_MARKER.touch(exist_ok=True)", advance)
        self.assertIn("dependencies_need_sync = bool(manifest_changes)", advance)
        self.assertIn("DEPENDENCY_RECONCILIATION_MARKER.unlink(missing_ok=True)", advance)

    def test_pinned_checks_block_until_interrupted_dependency_sync_is_reconciled(self):
        recorder = notebook_cell_source("0371f3240d314d0e")
        helpers = load_notebook_functions(
            recorder,
            {"require_dependencies_reconciled"},
            {"Path": Path},
        )

        with tempfile.TemporaryDirectory() as temporary:
            marker = Path(temporary) / "dependency-reconciliation-required"
            helpers["require_dependencies_reconciled"](marker)
            marker.touch()
            with self.assertRaisesRegex(RuntimeError, "locked dependencies are reconciled"):
                helpers["require_dependencies_reconciled"](marker)

        self.assertIn("require_dependencies_reconciled()", recorder)

    def test_source_sync_supports_safe_side_by_side_checkout(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        sync = "".join(notebook["cells"][1].get("source", []))

        compile(sync, str(NOTEBOOK), "exec")
        self.assertIn(
            'os.environ.get("QUANTLAB_DEST", "/content/QuantLab")',
            sync,
        )
        self.assertIn('DEST.parent != Path("/content")', sync)
        self.assertIn('re.fullmatch(r"[A-Za-z0-9_.-]+", DEST.name)', sync)
        self.assertIn("require_fresh_destination(destination)", sync)
        self.assertIn("sync_public_checkout(DEST, REF)", sync)
        self.assertIn("os.chdir(DEST)", sync)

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

    def test_frontend_static_build_uses_checkout_bound_paths(self):
        source = notebook_cell_source("f09d9790c35946a5ba5c1c5f5d0888fd")
        compile(source, "colab/00_setup.ipynb#frontend-static-export", "exec")
        for expected in (
            '"frontend-static-build-and-export-validation"',
            '"frontend-static-build"',
            '"frontend-static-export-validation"',
            'str(uv), "run", "--python", "3.12.10"',
            'static_export = DEST / "apps/web/out"',
            "if static_export.exists():",
            "shutil.rmtree(static_export)",
            "assert not static_export.exists() and not static_export.is_symlink()",
            'if not static_index.is_file() or static_index.is_symlink():',
            'static_revision.open("x", encoding="ascii")',
            'str(DEST / "scripts/validate_static_export.py")',
            'str(static_export)',
            "acquire_colab_verification_lock(",
            "_record_verification_check_locked(",
            "source_sha=frontend_preflight_sha",
            "release_colab_verification_lock(frontend_lock_file)",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, source)
        self.assertLess(
            source.index("assert not static_export.exists()"),
            source.index('"frontend-static-build"'),
        )
        self.assertNotIn("ignore_errors=True", source)
        self.assertNotIn('shutil.rmtree("apps/web/out"', source)
        self.assertNotIn('Path("apps/web/out")', source)

    def test_frontend_handoff_validates_and_downloads_deterministic_zip_by_default(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        handoff_index = next(
            index
            for index, cell in enumerate(notebook["cells"])
            if cell.get("id") == "frontend-export-handoff"
        )
        handoff = next(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if "quantlab-static-export-{run_id}.zip" in "".join(cell.get("source", []))
        )

        for required in (
            'Path("apps/web/out")',
            '"quantlab-source-revision.txt"',
            'subprocess.check_output(["git", "rev-parse", "HEAD"]',
            "len(source_revision) not in (40, 64)",
            "if source_revision != current_revision:",
            "scripts/validate_static_export.py",
            "path.is_symlink()",
            "key=lambda path: path.relative_to(export).as_posix()",
            "if any(not path.is_file() and not path.is_dir() for path in paths):",
            "date_time=(1980, 1, 1, 0, 0, 0)",
            "info.external_attr = (stat.S_IFREG | 0o644) << 16",
            "import stat",
            "datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')",
            "uuid.uuid4().hex[:8]",
            'Path(f"/content/quantlab-static-export-{run_id}.zip")',
            'Path(f"/content/quantlab-static-export-{run_id}.json")',
            'print(f"Source SHA-256:',
            'print(f"Archive SHA-256:',
            '"source_revision": source_revision',
            '"source_sha256": source_digest',
            '"archive_sha256": archive_sha',
            'from google.colab import files as colab_files',
            'PERSIST_EXPORT_TO_DRIVE = False',
            'if PERSIST_EXPORT_TO_DRIVE:',
            "persist_artifact(archive)",
            "persist_artifact(manifest)",
            'handoff_archive = archive.with_name(f"{archive.stem}-handoff.zip")',
            'handoff.write(archive, archive.name)',
            'handoff.write(manifest, manifest.name)',
            'hashlib.sha256(handoff_archive.read_bytes()).hexdigest()',
            'print(f"Handoff ZIP: {handoff_archive} SHA-256: {handoff_sha}")',
            'colab_files.download(str(handoff_archive))',
        ):
            self.assertIn(required, handoff)
        self.assertEqual(handoff.count("persist_artifact("), 2)
        self.assertEqual(handoff.count("files.download(str("), 1)
        self.assertNotIn("if len(files) != len(paths):", handoff)
        self.assertNotIn('archive = Path("/content/quantlab-static-export.zip")', handoff)
        instructions = "".join(notebook["cells"][handoff_index - 1].get("source", []))
        self.assertIn(
            "downloads one handoff ZIP containing the deterministic static ZIP "
            "and JSON integrity receipt",
            instructions,
        )
        self.assertIn("Keep the handoff outside the local source checkout", instructions)
        self.assertIn("Committing those artifacts before packaging changes `HEAD`", instructions)
        self.assertNotIn("commit them from the local private-repository checkout", instructions)
        self.assertIn("Colab source sync is anonymous and needs no GitHub token", instructions)
        self.assertIn("To opt into Drive persistence", instructions)
        self.assertIn("default download path does not require the helper", instructions)

    def test_frontend_handoff_default_download_and_drive_opt_in_branches(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        handoff = next(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if cell.get("id") == "frontend-export-handoff"
        )
        tree = ast.parse(handoff)
        flag_assignment = next(
            node
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name)
                and target.id == "PERSIST_EXPORT_TO_DRIVE"
                for target in node.targets
            )
        )
        self.assertIsInstance(flag_assignment.value, ast.Constant)
        self.assertIs(flag_assignment.value.value, False)
        colab_import = next(
            node
            for node in tree.body
            if isinstance(node, ast.ImportFrom)
            and node.module == "google.colab"
            and any(
                alias.name == "files" and alias.asname == "colab_files"
                for alias in node.names
            )
        )
        file_list_assignment = next(
            node
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "files"
                for target in node.targets
            )
            and isinstance(node.value, ast.ListComp)
        )
        drive_branch = next(
            node
            for node in tree.body
            if isinstance(node, ast.If)
            and isinstance(node.test, ast.Name)
            and node.test.id == "PERSIST_EXPORT_TO_DRIVE"
        )

        def run_branch(enabled: bool, *, use_notebook_default: bool):
            calls = []

            def persist(path):
                calls.append(("drive", Path(path).name))
                return Path("/drive") / Path(path).name

            def download(path):
                downloaded = Path(path)
                calls.append(("download", downloaded.name, downloaded.read_bytes()))

            fake_google = ModuleType("google")
            fake_google.__path__ = []
            fake_colab = ModuleType("google.colab")
            fake_colab.__path__ = []
            fake_colab.files = SimpleNamespace(download=download)
            fake_google.colab = fake_colab
            with tempfile.TemporaryDirectory() as temporary_directory:
                root = Path(temporary_directory)
                archive = root / "quantlab-static-export-run.zip"
                manifest = root / "quantlab-static-export-run.json"
                export_file = root / "index.html"
                archive_bytes = b"existing deterministic static ZIP bytes"
                manifest_bytes = b'{"archive_sha256":"verified-inner-hash"}\n'
                archive.write_bytes(archive_bytes)
                manifest.write_bytes(manifest_bytes)
                export_file.write_text("static export", encoding="utf-8")
                namespace = {
                    "PERSIST_EXPORT_TO_DRIVE": enabled,
                    "archive": archive,
                    "manifest": manifest,
                    "paths": [export_file],
                    "persist_artifact": persist,
                    "hashlib": hashlib,
                    "zipfile": zipfile,
                    "print": lambda *args, **kwargs: None,
                }
                nodes = [colab_import, file_list_assignment, drive_branch]
                if use_notebook_default:
                    nodes.insert(1, flag_assignment)
                module = ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[]))
                with patch.dict(
                    sys.modules,
                    {"google": fake_google, "google.colab": fake_colab},
                ):
                    exec(compile(module, "frontend-export-handoff", "exec"), namespace)
                self.assertIsInstance(namespace["files"], list)
                self.assertIs(namespace["colab_files"], fake_colab.files)
                return calls, archive_bytes, manifest_bytes

        default_calls, archive_bytes, manifest_bytes = run_branch(
            False, use_notebook_default=True
        )
        self.assertEqual(len(default_calls), 1)
        self.assertEqual(
            default_calls[0][:2],
            ("download", "quantlab-static-export-run-handoff.zip"),
        )
        with zipfile.ZipFile(io.BytesIO(default_calls[0][2])) as handoff:
            self.assertEqual(
                handoff.namelist(),
                ["quantlab-static-export-run.zip", "quantlab-static-export-run.json"],
            )
            self.assertEqual(
                handoff.read("quantlab-static-export-run.zip"), archive_bytes
            )
            self.assertEqual(
                handoff.read("quantlab-static-export-run.json"), manifest_bytes
            )
        self.assertEqual(
            run_branch(True, use_notebook_default=False)[0],
            [
                ("drive", "quantlab-static-export-run.zip"),
                ("drive", "quantlab-static-export-run.json"),
            ],
        )

    def test_training_bundle_records_the_synced_source_revision(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        training = next(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if 'run_quantlab_with_training_inputs(\n        "train"'
            in "".join(cell.get("source", []))
        )

        self.assertIn('"--source-revision"', training)
        self.assertIn("SOURCE_REVISION", training)
        workflow_source = (NOTEBOOK.parents[1] / "scripts" / "colab_workflows.py").read_text(
            encoding="utf-8"
        )
        self.assertIn('"source-revision.txt"', workflow_source)
        self.assertIn("write_text(source_revision +", workflow_source)

    def test_t058_training_and_archive_checks_are_sha_recorded(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
        helper = next(cell for cell in cells if "def run_quantlab_with_training_inputs" in cell)
        validation = next(cell for cell in cells if '"t058-validate-training"' in cell)
        training = next(cell for cell in cells if '"t058-training-export"' in cell)
        search = next(cell for cell in cells if '"t058-bounded-search"' in cell)

        self.assertIn(
            "verification_check, command_line, cwd=DEST, capture_stdout=True", helper
        )
        self.assertIn("return completed.stdout", helper)
        self.assertNotIn("subprocess.run", helper)
        self.assertIn(
            '"validate-training", verification_check="t058-validate-training"', validation
        )
        self.assertIn('verification_check="t058-training-export"', training)
        self.assertIn('verification_check="t058-bounded-search"', search)
        self.assertIn('"archive-training-output"', training)
        self.assertIn('"t058-training-output-archive"', training)
        self.assertIn("capture_stdout=True", training)
        self.assertIn("files.download(str(archive_path))", training)
        self.assertIn('provider"].casefold() == "synthetic"', training)

        workflow_source = (NOTEBOOK.parents[1] / "scripts" / "colab_workflows.py").read_text(
            encoding="utf-8"
        )
        self.assertIn('"quantlab-training-output-bundle-v1"', workflow_source)
        self.assertIn('"SHA256SUMS.json"', workflow_source)
        self.assertIn("provider input data is not included", workflow_source)

    def test_cli_training_cells_use_staged_inputs_and_skip_ui(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = {cell.get("id"): "".join(cell.get("source", [])) for cell in notebook["cells"]}
        setup = cells["f39e763a4b9142039e3a5a04f0cf7101"]
        training = cells["5e5fa166801a41c9963e1bf004a2aa18"]
        search = cells["cc934f0d8a044bf8bb019580b4e3a2ba"]

        for source in (setup, training, search):
            compile(source, "colab/00_setup.ipynb#CLI-training", "exec")
            self.assertIn('globals().get("_QUANTLAB_CLI_SHA")', source)
        self.assertIn('globals().get("_QUANTLAB_CLI_TRAINING_DIR")', setup)
        self.assertIn('globals().get("_QUANTLAB_CLI_TRAINING_DIR")', search)
        self.assertIn(r"/content/quantlab-inputs-[0-9a-f]{32}", setup)
        self.assertIn('"training-job.json"', setup)
        self.assertIn('"dataset-manifest.json"', setup)
        self.assertIn('"bars.parquet"', setup)
        self.assertIn('"eligibility.parquet"', setup)
        self.assertLess(
            setup.index("if cli_training_mode:"),
            setup.index("files.upload()"),
        )
        self.assertIn('QUANTLAB_CLI_ARTIFACT=', training)
        self.assertIn('files.download(str(archive_path))', training)
        self.assertIn('QUANTLAB_CLI_ARTIFACT=', search)
        self.assertIn('files.upload()', search)

    def test_cli_training_setup_reads_only_staged_regular_inputs(self):
        source = notebook_cell_source("f39e763a4b9142039e3a5a04f0cf7101")
        source_sha = "d" * 40
        cli_directory = "/content/quantlab-inputs-1234567890abcdef1234567890abcdef"
        upload_calls = []
        check_calls = []
        colab = ModuleType("google.colab")
        colab.files = SimpleNamespace(upload=lambda: upload_calls.append(True))

        with tempfile.TemporaryDirectory() as temporary:
            staged = Path(temporary) / "staged-inputs"
            staged.mkdir()
            content_root = Path(temporary) / "content"
            content_root.mkdir()
            input_bytes = {
                "training-job.json": json.dumps({
                    "job_id": "fixture",
                    "model": {"type": "ridge"},
                    "dataset": {"provider": "provider-fixture"},
                }).encode(),
                "dataset-manifest.json": b"",
                "bars.parquet": b"bars fixture",
                "eligibility.parquet": b"eligibility fixture",
                "observation_history.parquet": b"history fixture",
            }
            input_bytes["dataset-manifest.json"] = json.dumps({
                "provider": "synthetic",
                "files": {
                    name: hashlib.sha256(input_bytes[name]).hexdigest()
                    for name in (
                        "bars.parquet", "eligibility.parquet",
                        "observation_history.parquet",
                    )
                },
            }).encode()
            for name, content in input_bytes.items():
                (staged / name).write_bytes(content)

            def mapped_path(value):
                return {
                    cli_directory: staged,
                    "/content": content_root,
                }.get(str(value), Path(value))

            def run_check(name, command, *, cwd, capture_stdout):
                check_calls.append((name, command, cwd, capture_stdout))
                job_path = Path(command[command.index("--job-bundle") + 1])
                manifest_path = Path(command[command.index("--dataset-manifest") + 1])
                self.assertEqual(job_path.read_bytes(), input_bytes["training-job.json"])
                self.assertEqual(manifest_path.read_bytes(), input_bytes["dataset-manifest.json"])
                return SimpleNamespace(
                    stdout=json.dumps({"job_id": "fixture", "model": {"type": "ridge"}})
                )

            namespace = {
                "SOURCE_REVISION": source_sha,
                "_QUANTLAB_CLI_SHA": source_sha,
                "_QUANTLAB_CLI_TRAINING_DIR": cli_directory,
                "_VERIFICATION_RUN_ID": "20261226T204000Z-12345678",
                "uv": "uv",
                "DEST": Path(temporary) / "checkout",
                "run_verification_check": run_check,
                "json": json,
            }
            with patch("pathlib.Path", mapped_path), patch.dict(
                sys.modules, {"google.colab": colab}
            ):
                exec(compile(source, "<CLI training setup cell>", "exec"), namespace)

            self.assertEqual(upload_calls, [])
            training_data_directory = namespace["training_data_directory"]
            self.assertNotEqual(training_data_directory, staged)
            self.assertEqual(
                {path.name for path in training_data_directory.iterdir()},
                {"bars.parquet", "eligibility.parquet", "observation_history.parquet"},
            )
            for name in (
                "bars.parquet", "eligibility.parquet", "observation_history.parquet"
            ):
                self.assertEqual(
                    (training_data_directory / name).read_bytes(), input_bytes[name]
                )
            self.assertEqual(check_calls[0][0], "t058-validate-training")
            self.assertEqual(check_calls[0][3], True)

            (staged / "training-job.json").write_text(
                json.dumps({"job_id": "fixture", "dataset": {"provider": "synthetic"}}),
                encoding="utf-8",
            )
            with patch("pathlib.Path", mapped_path), patch.dict(
                sys.modules, {"google.colab": colab}
            ):
                with self.assertRaisesRegex(ValueError, "Synthetic CLI training accepts only"):
                    exec(compile(source, "<CLI synthetic extra Parquet>", "exec"), namespace)

            namespace["_QUANTLAB_CLI_SHA"] = "e" * 40
            with patch("pathlib.Path", mapped_path), patch.dict(
                sys.modules, {"google.colab": colab}
            ):
                with self.assertRaisesRegex(ValueError, "does not match"):
                    exec(compile(source, "<CLI training setup mismatch>", "exec"), namespace)
            self.assertEqual(upload_calls, [])

    def test_cli_training_output_uses_validated_zip_without_download(self):
        source_sha = "a" * 40
        messages = []
        downloads = []
        colab = ModuleType("google.colab")
        colab.files = SimpleNamespace(download=downloads.append)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            original = notebook_cell_source("5e5fa166801a41c9963e1bf004a2aa18")
            source = original.replace(
                'Path("/content/QuantLab-training-output")',
                f"Path({str(root / 'QuantLab-training-output')!r})",
            ).replace('Path("/content")', f"Path({str(root)!r})")
            job = {"job_id": "ridge-fixture", "dataset": {"provider": "synthetic"}}

            def run_training(command, *args, **_kwargs):
                self.assertEqual(command, "train")
                output_root = Path(args[args.index("--output-root") + 1])
                (output_root / job["job_id"]).mkdir(parents=True)
                return json.dumps({"result": {}, "comparison": {}})

            def run_check(_name, command, **_kwargs):
                archive_path = Path(command[command.index("--archive-path") + 1])
                archive_path.write_bytes(b"validated training bundle")
                receipt = {
                    "archive_path": str(archive_path),
                    "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
                    "receipt": {
                        "source_sha": source_sha,
                        "job_id": job["job_id"],
                        "data_included": False,
                    },
                }
                return SimpleNamespace(stdout=json.dumps(receipt))

            namespace = {
                "SOURCE_REVISION": source_sha,
                "_QUANTLAB_CLI_SHA": source_sha,
                "_QUANTLAB_CLI_TRAINING_DIR": str(root / "inputs"),
                "_VERIFICATION_RUN_ID": "20261226T200000Z-a1b2c3d4",
                "training_job": job,
                "cli_training_input_directory": root / "inputs",
                "training_data_directory": root / "data-only",
                "DEST": root / "checkout",
                "uv": "uv",
                "run_quantlab_with_training_inputs": run_training,
                "run_verification_check": run_check,
                "print": messages.append,
            }
            with patch.dict(sys.modules, {"google.colab": colab}):
                exec(compile(source, "<CLI training output cell>", "exec"), namespace)

            expected = root / f"quantlab-training-output-{source_sha}-{job['job_id']}.zip"
            self.assertEqual(downloads, [])
            self.assertTrue(
                any(
                    line.startswith(f"QUANTLAB_CLI_ARTIFACT={expected} SHA256=")
                    for line in messages
                )
            )

    def test_cli_training_search_archives_report_and_candidates_with_provenance(self):
        source_sha = "b" * 40
        run_id = "20261226T200000Z-a1b2c3d4"
        candidates_bytes = b'[{"alpha":1.0}]\n'
        downloads = []
        messages = []
        colab = ModuleType("google.colab")
        colab.files = SimpleNamespace(download=downloads.append)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            input_directory = root / "quantlab-inputs-1234567890abcdef1234567890abcdef"
            input_directory.mkdir()
            (input_directory / "hyperparameter-candidates.json").write_bytes(candidates_bytes)
            training_data_directory = root / "quantlab-training-data"
            training_data_directory.mkdir()
            for name in ("bars.parquet", "eligibility.parquet"):
                (training_data_directory / name).write_bytes(name.encode())
            run_directory = (
                root / "QuantLab-training-output" / f"{source_sha}-{run_id}" / "ridge-fixture"
            )
            run_directory.mkdir(parents=True)
            for name in (
                "model.qmodel", "training-result.json", "model-comparison.json",
                "dataset-manifest.json", "source-revision.txt",
            ):
                (run_directory / name).write_text("fixture\n", encoding="utf-8")
            (run_directory / "source-revision.txt").write_text(source_sha + "\n", encoding="ascii")
            source = notebook_cell_source("cc934f0d8a044bf8bb019580b4e3a2ba").replace(
                'Path("/content/QuantLab-training-output")',
                f"Path({str(root / 'QuantLab-training-output')!r})",
            ).replace('Path("/content")', f"Path({str(root)!r})")

            def run_search(command, *args, attachments=(), **_kwargs):
                self.assertEqual(command, "search")
                self.assertEqual(attachments[0][2], candidates_bytes)
                candidate_hash = hashlib.sha256(candidates_bytes).hexdigest()
                report = {
                    "source_revision": source_sha,
                    "training_job_sha256": "c" * 64,
                    "best_validation_mse": 0.1,
                    "trials": [{"settings": {"alpha": 1.0}}],
                    "best_settings": {"alpha": 1.0},
                    "candidate_settings_sha256": candidate_hash,
                }
                (run_directory / "hyperparameter-search.json").write_text(
                    json.dumps(report), encoding="utf-8"
                )
                return json.dumps(report)

            namespace = {
                "SOURCE_REVISION": source_sha,
                "_QUANTLAB_CLI_SHA": source_sha,
                "_QUANTLAB_CLI_TRAINING_DIR": str(input_directory),
                "_VERIFICATION_RUN_ID": run_id,
                "training_job": {"job_id": "ridge-fixture", "dataset": {"provider": "synthetic"}},
                "cli_training_input_directory": input_directory,
                "training_data_directory": training_data_directory,
                "run_quantlab_with_training_inputs": run_search,
                "print": messages.append,
            }
            with patch.dict(sys.modules, {"google.colab": colab}):
                exec(compile(source, "<CLI training search cell>", "exec"), namespace)

            archive_path = root / f"quantlab-training-search-{source_sha}-{run_id}.zip"
            self.assertEqual(downloads, [])
            self.assertTrue(
                any(
                    line.startswith(f"QUANTLAB_CLI_ARTIFACT={archive_path} SHA256=")
                    for line in messages
                )
            )
            with zipfile.ZipFile(archive_path) as archive:
                self.assertEqual(set(archive.namelist()), {
                    "hyperparameter-search.json", "hyperparameter-candidates.json"
                })
                self.assertIsNone(archive.testzip())
                report = json.loads(archive.read("hyperparameter-search.json"))
                self.assertEqual(report["source_revision"], source_sha)
                self.assertEqual(
                    report["candidate_settings_sha256"],
                    hashlib.sha256(candidates_bytes).hexdigest(),
                )

    def test_t061_lightgbm_rejects_stale_inputs_before_creating_output_root(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        workflow = next(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if '"t061-lightgbm-training-export"' in "".join(cell.get("source", []))
        )
        setup = workflow[:workflow.index('t061_lightgbm_dataset = t061_lightgbm_root / "dataset"')]
        source_revision = "a" * 40

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "t061-output"
            dataset = output / "dataset"
            dataset.mkdir(parents=True)
            for name in ("dataset-manifest.json", "training-job.json"):
                (output / name).write_text("{}", encoding="utf-8")
            (output / "source-revision.txt").write_text("b" * 40 + "\n", encoding="ascii")
            preflight_calls = []

            def run_verification_check(check_name, command, *, cwd=None):
                preflight_calls.append((check_name, command, cwd))

            setup = setup.replace('Path("/content")', f"Path({str(root)!r})")
            files_module = ModuleType("google.colab.files")
            colab_module = ModuleType("google.colab")
            colab_module.files = files_module
            google_module = ModuleType("google")
            google_module.colab = colab_module
            namespace = {
                "SOURCE_REVISION": source_revision,
                "t061_output": output,
                "DEST": root,
                "run_verification_check": run_verification_check,
            }
            with patch.dict(
                sys.modules,
                {"google": google_module, "google.colab": colab_module},
            ):
                with self.assertRaisesRegex(
                    ValueError, "T061 synthetic inputs belong to a different source revision"
                ):
                    exec(compile(setup, "<T061 LightGBM preflight>", "exec"), namespace)

            self.assertEqual(
                preflight_calls,
                [("t061-lightgbm-hpo-source-preflight", ["git", "rev-parse", "HEAD"], root)],
            )
            self.assertFalse(namespace["t061_lightgbm_root"].exists())

    def test_t061_lightgbm_hpo_import_vertical_is_generated_only_and_appended(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = notebook["cells"]
        sources = ["".join(cell.get("source", [])) for cell in cells]
        instructions = next(
            source
            for source in sources
            if "## Generated-only LightGBM default-model export" in source
        )
        workflow = next(
            source
            for source in sources
            if '"t061-lightgbm-training-export"' in source
        )

        instructions_index = sources.index(instructions)
        workflow_index = sources.index(workflow)
        lifecycle_gate_index = next(
            index
            for index, source in enumerate(sources)
            if "## T048 generated-only Backtesting job lifecycle" in source
        )
        self.assertEqual(workflow_index, instructions_index + 1)
        self.assertLess(workflow_index, lifecycle_gate_index)
        self.assertIn("shared-core LightGBM defaults", instructions)
        self.assertIn("the report's best_settings are diagnostic only", instructions)
        self.assertIn(
            "not applied to or used to retrain the exported model.qmodel",
            instructions,
        )
        compile(workflow, "colab/00_setup.ipynb#t061-lightgbm", "exec")
        self.assertIn('"t061-lightgbm-hpo-source-preflight"', workflow)
        self.assertIn('["git", "rev-parse", "HEAD"]', workflow)
        self.assertLess(
            workflow.index('"t061-lightgbm-hpo-source-preflight"'),
            workflow.index("t061_lightgbm_root.mkdir()"),
        )
        self.assertLess(
            workflow.index('read_text(encoding="ascii") != SOURCE_REVISION + "\\n"'),
            workflow.index("t061_lightgbm_root.mkdir()"),
        )
        child_programs = {}
        for node in ast.walk(ast.parse(workflow)):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in {
                        "t061_lightgbm_job_builder",
                        "t061_lightgbm_bundle_reader",
                        "t061_lightgbm_candidate_normalizer",
                    }:
                        child_programs[target.id] = ast.literal_eval(node.value)
        self.assertEqual(len(child_programs), 3)
        for name, program in child_programs.items():
            compile(program, f"colab/00_setup.ipynb#{name}", "exec")
        self.assertFalse(
            any(
                line.lstrip().startswith(("import quantlab_core", "from quantlab_core"))
                for line in workflow.splitlines()
            )
        )
        for expected in (
            "t061_output / \"dataset-manifest.json\"",
            "t061_output / \"training-job.json\"",
            "shutil.copytree(t061_lightgbm_source_dataset, t061_lightgbm_dataset)",
            't061_lightgbm_manifest.get("provider") != "synthetic"',
            '"license_review" in t061_lightgbm_manifest',
            '"scripts/colab_workflows.py", "train"',
            '"scripts/colab_workflows.py", "search"',
            '"--source-revision", SOURCE_REVISION',
            '"import quantlab_core as core; "',
            '"import quantlab_core.lightgbm_regression as lightgbm; "',
            '"--python", "3.12.10"',
            "core.make_training_job_bundle(job)",
            "core.load_model_bundle(pathlib.Path(sys.argv[1]).read_bytes())",
            '"dataset_manifest_sha256"',
            '"input_files_sha256"',
            '"seed": t061_lightgbm_job["seed"]',
            '"model_bundle_sha256"',
            '"synthetic_only_not_market_evidence"',
            "core.normalize_hyperparameter_candidates(candidates, 'lightgbm')",
            'set(settings)\n        != {"learning_rate", "num_leaves", "num_boost_round"}',
            '"t061-lightgbm-research-models-hpo-browser"',
            '"scripts/colab_browser_targeted.py"',
            '"--section", "research-models"',
            '"--synthetic-hyperparameter-search-report"',
            "any(not isinstance(trial, dict) for trial in t061_lightgbm_report_trials)",
            '"training-result.json"',
            '"model.qmodel"',
            'files.download(str(t061_lightgbm_archive_path))',
        ):
            self.assertIn(expected, workflow)
        self.assertIn("same immutable synthetic snapshot", instructions)
        self.assertIn("makes no performance claim", instructions)


    def test_all_static_export_cells_refuse_an_active_verification_lock(self):
        source_sha = "a" * 40
        cells = (
            "f09d9790c35946a5ba5c1c5f5d0888fd",
            "t048-backtest-job-lifecycle",
            "t042-dashboard-persistence",
        )
        for cell_id in cells:
            with self.subTest(cell_id=cell_id), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                export = root / "apps" / "web" / "out"
                export.mkdir(parents=True)
                (export / "index.html").write_text("sentinel", encoding="utf-8")
                (export / "quantlab-source-revision.txt").write_text(
                    source_sha + "\n", encoding="ascii"
                )
                sentinel = (export / "index.html").read_bytes()
                helpers = load_colab_stage_helpers(root)
                active_lock = helpers["acquire_colab_verification_lock"](
                    "existing-verification", source_sha, root=root
                )
                def run_check(name, command, **kwargs):
                    if name.endswith("static-build"):
                        export.mkdir(parents=True, exist_ok=True)
                        (export / "index.html").write_text("built", encoding="utf-8")

                namespace = {
                    "DEST": root,
                    "SOURCE_REVISION": source_sha,
                    "_COLAB_LOCK_ROOT": root,
                    "Path": Path,
                    "uv": "uv",
                    "record_verification_check": lambda *args, **kwargs: source_sha,
                    "acquire_colab_verification_lock": helpers[
                        "acquire_colab_verification_lock"
                    ],
                    "release_colab_verification_lock": helpers[
                        "release_colab_verification_lock"
                    ],
                    "run_verification_check": run_check,
                }
                try:
                    with patch("subprocess.check_output", return_value=source_sha + "\n"):
                        with self.assertRaisesRegex(RuntimeError, "already running"):
                            exec(
                                compile(
                                    notebook_cell_source(cell_id),
                                    f"<notebook {cell_id}>",
                                    "exec",
                                ),
                                namespace,
                            )
                    self.assertEqual((export / "index.html").read_bytes(), sentinel)
                finally:
                    helpers["release_colab_verification_lock"](active_lock)

    def _execute_static_export_cell(
        self, cell_id, root, source_sha, *, dirty_at=None, lock_error=None,
        check_error=None, build_action=None,
    ):
        source = notebook_cell_source(cell_id)
        events = []
        state = {"locked": False, "preflights": 0}

        def preflight(check_name, *, report=True):
            state["preflights"] += 1
            events.append(("preflight", check_name, report))
            if state["preflights"] == dirty_at:
                raise RuntimeError("Verification checkout has tracked or untracked changes.")
            return source_sha

        def acquire(operation, sha, *, root):
            events.append(("acquire", operation, sha))
            if lock_error:
                raise lock_error
            state["locked"] = True
            return "lock-handle"

        def release(lock_file):
            events.append(("release", lock_file))
            state["locked"] = False

        def record_locked(name, command, *, source_sha, cwd=None):
            self.assertTrue(state["locked"])
            events.append(("check", name, list(command), source_sha, cwd))
            if check_error == name:
                raise RuntimeError(f"{name} failed")
            if name.endswith("static-build") and build_action:
                build_action(root / "apps" / "web" / "out")

        namespace = {
            "DEST": root,
            "SOURCE_REVISION": source_sha,
            "_COLAB_LOCK_ROOT": root,
            "uv": "uv",
            "record_verification_check": preflight,
            "acquire_colab_verification_lock": acquire,
            "release_colab_verification_lock": release,
            "_record_verification_check_locked": record_locked,
        }
        error = None
        with patch("subprocess.check_output", return_value=source_sha + "\n"):
            try:
                exec(compile(source, "<T042 notebook cell>", "exec"), namespace)
            except Exception as caught:
                error = caught
        return events, state, error

    def test_static_export_cells_reject_dirty_preflight_and_under_lock(self):
        cells = (
            "f09d9790c35946a5ba5c1c5f5d0888fd",
            "t048-backtest-job-lifecycle",
            "t042-dashboard-persistence",
        )
        for cell_id in cells:
            for dirty_at in (1, 2):
                with (
                    self.subTest(cell_id=cell_id, dirty_at=dirty_at),
                    tempfile.TemporaryDirectory() as temp_dir,
                ):
                    root = Path(temp_dir)
                    export = root / "apps" / "web" / "out"
                    export.mkdir(parents=True)
                    sentinel = export / "index.html"
                    sentinel.write_text("preserve", encoding="utf-8")
                    before = sentinel.read_bytes()
                    events, state, error = self._execute_static_export_cell(
                        cell_id, root, "a" * 40, dirty_at=dirty_at
                    )
                    self.assertIsInstance(error, RuntimeError)
                    self.assertEqual(sentinel.read_bytes(), before)
                    self.assertFalse(any(event[0] == "check" for event in events))
                    self.assertFalse(state["locked"])
                    self.assertEqual(events[-1][0], "release" if dirty_at == 2 else "preflight")

    def test_static_export_cells_exclusively_stamp_and_keep_symlink_targets(self):
        cells = (
            "f09d9790c35946a5ba5c1c5f5d0888fd",
            "t048-backtest-job-lifecycle",
            "t042-dashboard-persistence",
        )
        for cell_id in cells:
            with self.subTest(cell_id=cell_id), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                target = root / "stamp-target"
                target.write_text("preserve", encoding="ascii")

                def build_with_marker_symlink(static_root):
                    static_root.mkdir(parents=True, exist_ok=True)
                    (static_root / "index.html").write_text("built", encoding="utf-8")
                    (static_root / "quantlab-source-revision.txt").symlink_to(target)

                events, state, error = self._execute_static_export_cell(
                    cell_id,
                    root,
                    "a" * 40,
                    build_action=build_with_marker_symlink,
                )
                self.assertIsInstance(error, FileExistsError)
                self.assertEqual(target.read_text(encoding="ascii"), "preserve")
                checks = [event[1] for event in events if event[0] == "check"]
                build_name = (
                    "frontend-static-build"
                    if cell_id == "f09d9790c35946a5ba5c1c5f5d0888fd"
                    else f"{cell_id.split('-')[0]}-static-build"
                )
                self.assertEqual(checks, [build_name])
                self.assertFalse(state["locked"])
                self.assertEqual(events[-1], ("release", "lock-handle"))

    def test_static_export_cells_stop_after_each_failed_recorded_check(self):
        names_by_cell = {
            "f09d9790c35946a5ba5c1c5f5d0888fd": (
                "frontend-static-build",
                "frontend-static-export-validation",
            ),
            "t048-backtest-job-lifecycle": (
                "t048-static-build",
                "t048-static-export-validation",
                "t048-backtest-job-lifecycle",
            ),
            "t042-dashboard-persistence": (
                "t042-static-build",
                "t042-static-export-validation",
                "t042-dashboard-persistence",
            ),
        }
        for cell_id, names in names_by_cell.items():
            for failed_name in names:
                with (
                    self.subTest(cell_id=cell_id, failed_name=failed_name),
                    tempfile.TemporaryDirectory() as temp_dir,
                ):
                    root = Path(temp_dir)

                    def build(static_root):
                        static_root.mkdir(parents=True, exist_ok=True)
                        (static_root / "index.html").write_text("built", encoding="utf-8")

                    events, state, error = self._execute_static_export_cell(
                        cell_id,
                        root,
                        "a" * 40,
                        check_error=failed_name,
                        build_action=build,
                    )
                    self.assertIsInstance(error, RuntimeError)
                    checks = [event[1] for event in events if event[0] == "check"]
                    self.assertEqual(checks, list(names[: names.index(failed_name) + 1]))
                    self.assertFalse(state["locked"])
                    self.assertEqual(events[-1], ("release", "lock-handle"))

    def test_frontend_static_build_rebuilds_a_matching_same_sha_export(self):
        source_sha = "a" * 40
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            export = root / "apps" / "web" / "out"
            export.mkdir(parents=True)
            index = export / "index.html"
            index.write_text("old sentinel", encoding="utf-8")
            (export / "quantlab-source-revision.txt").write_text(
                source_sha + "\n", encoding="ascii"
            )

            def build(static_root):
                static_root.mkdir(parents=True, exist_ok=True)
                (static_root / "index.html").write_text("fresh build", encoding="utf-8")

            events, state, error = self._execute_static_export_cell(
                "f09d9790c35946a5ba5c1c5f5d0888fd",
                root,
                source_sha,
                build_action=build,
            )
            self.assertIsNone(error)
            self.assertEqual(index.read_text(encoding="utf-8"), "fresh build")
            self.assertEqual(
                (export / "quantlab-source-revision.txt").read_text(encoding="ascii"),
                source_sha + "\n",
            )
            self.assertEqual(
                [event[1] for event in events if event[0] == "check"],
                ["frontend-static-build", "frontend-static-export-validation"],
            )
            self.assertFalse(state["locked"])

    def test_static_export_cells_keep_success_check_order_and_t048_t042_reuse(self):
        source_sha = "a" * 40
        cells = {
            "f09d9790c35946a5ba5c1c5f5d0888fd": [
                "frontend-static-build", "frontend-static-export-validation"
            ],
            "t048-backtest-job-lifecycle": [
                "t048-static-build", "t048-static-export-validation",
                "t048-backtest-job-lifecycle",
            ],
            "t042-dashboard-persistence": [
                "t042-static-build", "t042-static-export-validation",
                "t042-dashboard-persistence",
            ],
        }
        for cell_id, build_checks in cells.items():
            with (
                self.subTest(cell_id=cell_id, mode="build"),
                tempfile.TemporaryDirectory() as temp_dir,
            ):
                root = Path(temp_dir)
                def build(static_root):
                    static_root.mkdir(parents=True, exist_ok=True)
                    (static_root / "index.html").write_text("built", encoding="utf-8")
                events, state, error = self._execute_static_export_cell(
                    cell_id, root, source_sha, build_action=build
                )
                self.assertIsNone(error)
                checks = [event[1] for event in events if event[0] == "check"]
                self.assertEqual(checks, build_checks)
                export = root / "apps" / "web" / "out"
                self.assertTrue((export / "index.html").is_file())
                self.assertEqual(
                    (export / "quantlab-source-revision.txt").read_text(encoding="ascii"),
                    source_sha + "\n",
                )
                self.assertFalse(state["locked"])

            if cell_id == "f09d9790c35946a5ba5c1c5f5d0888fd":
                continue
            with (
                self.subTest(cell_id=cell_id, mode="reuse"),
                tempfile.TemporaryDirectory() as temp_dir,
            ):
                root = Path(temp_dir)
                export = root / "apps" / "web" / "out"
                export.mkdir(parents=True)
                (export / "index.html").write_text("static", encoding="utf-8")
                (export / "quantlab-source-revision.txt").write_text(
                    source_sha + "\n", encoding="ascii"
                )
                events, state, error = self._execute_static_export_cell(
                    cell_id, root, source_sha
                )
                self.assertIsNone(error)
                self.assertEqual(
                    [event[1] for event in events if event[0] == "check"],
                    build_checks[1:],
                )
                self.assertFalse(state["locked"])

    def test_t042_dashboard_persistence_gate_reuses_only_pinned_regular_export(self):
        guidance = notebook_cell_source("t042-dashboard-persistence-guidance")
        check = notebook_cell_source("t042-dashboard-persistence")
        compile(check, "colab/00_setup.ipynb#t042-dashboard-persistence", "exec")
        for expected in (
            'if t042_clone_head != SOURCE_REVISION:',
            'record_verification_check("t042-dashboard-persistence")',
            'if t042_locked_sha != t042_preflight_sha:',
            'acquire_colab_verification_lock(',
            'if t042_static_root.is_symlink():',
            't042_static_revision.read_text(encoding="ascii") != SOURCE_REVISION + "\\n"',
            '"t042-static-build"',
            '"t042-static-export-validation"',
            '"t042-dashboard-persistence"',
            'source_sha=t042_preflight_sha',
            't042_static_revision.open("x", encoding="ascii")',
            '"--python", "3.12.10"',
            '"--with", "playwright==1.63.0", "python"',
            'str(uv), "run", "--python", "3.12.10"',
            '"scripts/colab_browser_smoke.py"',
            '"--t042-dashboard-persistence-only"',
            'finally:',
            'release_colab_verification_lock(t042_lock_file)',
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, check)
        self.assertIn("generated T048 jobs", guidance)
        self.assertIn("no provider data or credentials", guidance)
        self.assertIn("makes no performance claim", guidance)

    def test_t042_wrong_sha_lock_refusal_and_dirty_checkout_are_read_only(self):
        source = notebook_cell_source("t042-dashboard-persistence")
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            calls = []
            namespace = {
                "DEST": root,
                "SOURCE_REVISION": "a" * 40,
                "record_verification_check": lambda *args, **kwargs: calls.append(args),
            }
            with patch("subprocess.check_output", return_value="b" * 40 + "\n"):
                with self.assertRaisesRegex(RuntimeError, "clone HEAD"):
                    exec(compile(source, "<T042 notebook cell>", "exec"), namespace)
            self.assertEqual(calls, [])

            export = root / "apps" / "web" / "out"
            export.mkdir(parents=True)
            index = export / "index.html"
            index.write_text("preserve", encoding="utf-8")
            for case in ("lock-refused", "dirty-preflight", "dirty-locked"):
                with self.subTest(case=case):
                    before = index.read_bytes()
                    events, state, error = self._execute_static_export_cell(
                        "t042-dashboard-persistence",
                        root,
                        "a" * 40,
                        lock_error=RuntimeError("lock busy") if case == "lock-refused" else None,
                        dirty_at={"dirty-preflight": 1, "dirty-locked": 2}.get(case),
                    )
                    self.assertIsInstance(error, RuntimeError)
                    self.assertEqual(index.read_bytes(), before)
                    self.assertFalse(any(event[0] == "check" for event in events))
                    self.assertEqual(state["locked"], False)
                    if case == "dirty-locked":
                        self.assertIn(("release", "lock-handle"), events)
                    if case == "dirty-preflight":
                        self.assertFalse(any(event[0] == "acquire" for event in events))

    def test_t042_reuses_matching_export_and_builds_invalid_export_under_lock(self):
        source_sha = "a" * 40
        for state_name in ("valid", "missing", "mismatched", "index-symlink", "revision-symlink"):
            with self.subTest(state=state_name), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                export = root / "apps" / "web" / "out"
                export.mkdir(parents=True)
                index = export / "index.html"
                revision = export / "quantlab-source-revision.txt"
                if state_name != "missing":
                    index.write_text("static", encoding="utf-8")
                    revision.write_text(
                        "c" * 40 + "\n" if state_name == "mismatched" else source_sha + "\n",
                        encoding="ascii",
                    )
                if state_name == "index-symlink":
                    index.unlink()
                    index.symlink_to(root / "external-index")
                    (root / "external-index").write_text("not valid", encoding="utf-8")
                if state_name == "revision-symlink":
                    revision.unlink()
                    revision.symlink_to(root / "external-revision")
                    (root / "external-revision").write_text(source_sha + "\n", encoding="ascii")

                def build(static_root):
                    static_root.mkdir(parents=True, exist_ok=True)
                    (static_root / "index.html").write_text("rebuilt", encoding="utf-8")

                events, state, error = self._execute_static_export_cell(
                    "t042-dashboard-persistence",
                    root,
                    source_sha,
                    build_action=build,
                )
                self.assertIsNone(error)
                checks = [event[1] for event in events if event[0] == "check"]
                expected_checks = (
                    ["t042-static-export-validation", "t042-dashboard-persistence"]
                    if state_name == "valid"
                    else [
                        "t042-static-build",
                        "t042-static-export-validation",
                        "t042-dashboard-persistence",
                    ]
                )
                self.assertEqual(checks, expected_checks)
                self.assertEqual(revision.read_text(encoding="ascii"), source_sha + "\n")
                check_events = [event for event in events if event[0] == "check"]
                self.assertEqual({event[3] for event in check_events}, {source_sha})
                self.assertIn("--t042-dashboard-persistence-only", check_events[-1][2])
                self.assertFalse(state["locked"])
                self.assertEqual(events[-1][0], "release")

    def test_t042_dashboard_persistence_symlink_stamp_and_failed_validation_stop_safely(self):
        source_sha = "a" * 40
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            export = root / "apps" / "web" / "out"
            target = root / "stamp-target"
            target.write_text("keep", encoding="ascii")

            def build_with_symlink(static_root):
                static_root.mkdir(parents=True, exist_ok=True)
                (static_root / "index.html").write_text("rebuilt", encoding="utf-8")
                (static_root / "quantlab-source-revision.txt").symlink_to(target)

            events, state, error = self._execute_static_export_cell(
                "t042-dashboard-persistence",
                root,
                source_sha,
                build_action=build_with_symlink,
            )
            self.assertIsInstance(error, FileExistsError)
            self.assertEqual(target.read_text(encoding="ascii"), "keep")
            checks = [event[1] for event in events if event[0] == "check"]
            self.assertEqual(checks, ["t042-static-build"])
            self.assertFalse(state["locked"])
            self.assertEqual(events[-1], ("release", "lock-handle"))

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            export = root / "apps" / "web" / "out"
            export.mkdir(parents=True)
            (export / "index.html").write_text("static", encoding="utf-8")
            (export / "quantlab-source-revision.txt").write_text(
                source_sha + "\n", encoding="ascii"
            )
            events, state, error = self._execute_static_export_cell(
                "t042-dashboard-persistence",
                root,
                source_sha,
                check_error="t042-static-export-validation",
            )
            self.assertIsInstance(error, RuntimeError)
            self.assertEqual(
                [event[1] for event in events if event[0] == "check"],
                ["t042-static-export-validation"],
            )
            self.assertFalse(state["locked"])
            self.assertEqual(events[-1], ("release", "lock-handle"))

    def test_t048_backtest_job_lifecycle_gate_is_pinned_and_generated_only(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = notebook["cells"]
        guidance = next(
            cell for cell in cells
            if cell.get("id") == "t048-backtest-job-lifecycle-guidance"
        )
        check = next(
            cell for cell in cells if cell.get("id") == "t048-backtest-job-lifecycle"
        )
        instructions_source = "".join(guidance.get("source", []))
        check_source = "".join(check.get("source", []))

        self.assertEqual(guidance["cell_type"], "markdown")
        self.assertEqual(guidance["id"], "t048-backtest-job-lifecycle-guidance")
        self.assertEqual(check["cell_type"], "code")
        self.assertEqual(check["id"], "t048-backtest-job-lifecycle")
        compile(check_source, "colab/00_setup.ipynb#t048-backtest-job-lifecycle", "exec")
        for expected in (
            '["git", "-C", str(DEST), "rev-parse", "HEAD"]',
            "if t048_clone_head != SOURCE_REVISION:",
            'record_verification_check("t048-backtest-job-lifecycle")',
            "acquire_colab_verification_lock(",
            "if t048_locked_sha != t048_preflight_sha:",
            "if t048_needs_static_build:",
            "if t048_static_root.exists():",
            "shutil.rmtree(t048_static_root)",
            "assert not t048_static_root.exists() and not t048_static_root.is_symlink()",
            '"t048-static-build"',
            '"t048-static-export-validation"',
            '"scripts" / "validate_static_export.py"',
            '"t048-backtest-job-lifecycle"',
            '"--project", str(DEST), "--python", "3.12.10"',
            '"--with", "playwright==1.63.0", "python"',
            'str(uv), "run", "--python", "3.12.10"',
            '"scripts/colab_browser_smoke.py"',
            '"--t048-backtest-job-lifecycle-only"',
            "_record_verification_check_locked(",
            't048_static_revision.open("x", encoding="ascii")',
            'finally:',
            'release_colab_verification_lock(t048_lock_file)',
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, check_source)
        self.assertNotIn("ignore_errors=True", check_source)
        self.assertLess(
            check_source.index("assert not t048_static_root.exists()"),
            check_source.index('"t048-static-build"'),
        )
        for expected in (
            "generated synthetic demo only",
            "no provider data",
            "no broker orders",
            "makes no performance claim",
        ):
            with self.subTest(guidance=expected):
                self.assertIn(expected, instructions_source)


if __name__ == "__main__":
    unittest.main()
