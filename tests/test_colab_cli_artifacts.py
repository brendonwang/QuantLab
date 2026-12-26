import hashlib
import importlib.util
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "colab_cli_artifacts",
    Path(__file__).resolve().parents[1] / "scripts" / "colab_cli_artifacts.py",
)
ARTIFACTS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ARTIFACTS)


SHA = "a" * 40
OTHER_SHA = "b" * 40


def _archive_bytes(*, corrupt_index=False):
    contents = {
        f"{SHA}/pytest.log": b"passed\n",
        f"{OTHER_SHA}/manifest.json": b"{}\n",
    }
    index = {
        "run_id": None,
        "run_ids": ["run-one", "run-two"],
        "records": [
            {
                "source_sha": source_sha,
                "file": name.split("/", 1)[1],
                "sha256": hashlib.sha256(content).hexdigest(),
            }
            for name, content in contents.items()
            for source_sha in [name.split("/", 1)[0]]
        ],
    }
    if corrupt_index:
        index["records"][0]["sha256"] = "0" * 64
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "fixture.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for name, content in contents.items():
                archive.writestr(name, content)
            archive.writestr("index.json", json.dumps(index))
        return path.read_bytes()


def _notebook(remote, digest):
    return {
        "cells": [
            {
                "cell_type": "code",
                "execution_count": None,
                "outputs": [
                    {
                        "output_type": "stream",
                        "name": "stdout",
                        "text": [
                            f"noise\nCOLAB_EVIDENCE_ARCHIVE={remote} SHA256={digest}\n"
                        ],
                    }
                ],
            }
        ]
    }


class ColabCliArtifactTests(unittest.TestCase):
    def test_downloads_and_validates_evidence_archive_without_unpacking(self):
        payload = _archive_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        remote = "/content/quantlab-verification-evidence-20261226T120000Z-1234abcd.zip"

        def download(args, **kwargs):
            self.assertEqual(
                args,
                ["colab", "download", "-s", "session-1", remote, args[-1]],
            )
            Path(args[-1]).write_bytes(payload)

        with tempfile.TemporaryDirectory() as temp, patch.object(
            ARTIFACTS.subprocess, "run", side_effect=download
        ) as run:
            paths = ARTIFACTS.collect_artifacts(
                _notebook(remote, digest), sha=SHA, directory=Path(temp),
                cli=["colab"], session="session-1"
            )
            self.assertEqual(len(paths), 1)
            self.assertEqual(paths[0].read_bytes(), payload)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(list(Path(temp).iterdir()), paths)

    def test_rejects_download_hash_mismatch_and_cleans_temporary_file(self):
        payload = _archive_bytes()
        remote = "/content/quantlab-verification-evidence-20261226T120000Z-1234abcd.zip"

        def download(args, **kwargs):
            Path(args[-1]).write_bytes(payload)

        with tempfile.TemporaryDirectory() as temp, patch.object(
            ARTIFACTS.subprocess, "run", side_effect=download
        ):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                ARTIFACTS.collect_artifacts(
                    _notebook(remote, "0" * 64), sha=SHA,
                    directory=Path(temp), cli=["colab"], session="session-1"
                )
            self.assertEqual(list(Path(temp).iterdir()), [])

    def test_ignores_stderr_even_when_execution_count_is_none(self):
        remote = "/content/../private.zip"
        notebook = _notebook(remote, "0" * 64)
        notebook["cells"][0]["outputs"][0]["name"] = "stderr"
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(ARTIFACTS.subprocess, "run") as run,
        ):
            self.assertEqual(
                ARTIFACTS.collect_artifacts(
                    notebook, sha=SHA, directory=Path(temp), cli=["colab"], session="session-1"
                ),
                [],
            )
            run.assert_not_called()

    def test_rejects_filename_pinned_to_another_source_sha(self):
        notebook = _notebook(f"/content/quantlab-t061-{'b' * 40}.zip", "0" * 64)
        text = notebook["cells"][0]["outputs"][0]["text"][0].replace(
            "COLAB_EVIDENCE_ARCHIVE=", "QUANTLAB_CLI_ARTIFACT="
        )
        notebook["cells"][0]["outputs"][0]["text"] = [text]
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(ARTIFACTS.subprocess, "run") as run,
        ):
            with self.assertRaisesRegex(ValueError, "different source SHA"):
                ARTIFACTS.collect_artifacts(
                    notebook, sha=SHA, directory=Path(temp), cli=["colab"], session="session-1"
                )
            run.assert_not_called()

    def test_rejects_unapproved_path_in_executed_stdout(self):
        notebook = _notebook("/content/other.zip", "0" * 64)
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(ARTIFACTS.subprocess, "run") as run,
        ):
            with self.assertRaisesRegex(ValueError, "Unapproved"):
                ARTIFACTS.collect_artifacts(
                    notebook, sha=SHA, directory=Path(temp), cli=["colab"], session="session-1"
                )
            run.assert_not_called()

    def test_rejects_bad_index_digest(self):
        payload = _archive_bytes(corrupt_index=True)
        remote = "/content/quantlab-verification-evidence-20261226T120000Z-1234abcd.zip"

        def download(args, **kwargs):
            Path(args[-1]).write_bytes(payload)

        with tempfile.TemporaryDirectory() as temp, patch.object(
            ARTIFACTS.subprocess, "run", side_effect=download
        ):
            with self.assertRaisesRegex(ValueError, "index|record|hash"):
                ARTIFACTS.collect_artifacts(
                    _notebook(remote, hashlib.sha256(payload).hexdigest()), sha=SHA,
                    directory=Path(temp), cli=["colab"], session="session-1"
                )

    def test_does_not_overwrite_existing_archive(self):
        payload = _archive_bytes()
        remote = "/content/quantlab-verification-evidence-20261226T120000Z-1234abcd.zip"
        digest = hashlib.sha256(payload).hexdigest()
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(ARTIFACTS.subprocess, "run") as run,
        ):
            target = Path(temp) / remote.rsplit("/", 1)[-1]
            target.write_bytes(b"keep")
            with self.assertRaises(FileExistsError):
                ARTIFACTS.collect_artifacts(
                    _notebook(remote, digest), sha=SHA, directory=Path(temp),
                    cli=["colab"], session="session-1"
                )
            self.assertEqual(target.read_bytes(), b"keep")
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
