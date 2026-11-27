import hashlib
import io
import json
import runpy
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "import_colab_static_export.py"
IMPORTER = runpy.run_path(str(SCRIPT))
stage_export = IMPORTER["stage_export"]
stage_from_receipt = IMPORTER["stage_from_receipt"]
check_archive_limits = IMPORTER["_check_archive_limits"]
PACKAGE_SCRIPT = SCRIPT.with_name("package_macos.py")
MANIFEST_VALIDATOR = runpy.run_path(str(SCRIPT.with_name("validate_macos_release_manifest.py")))[
    "validate_release_manifest"
]


class ColabStaticExportImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.revision = "a" * 40
        self.archive = self.root / "export.zip"
        with zipfile.ZipFile(self.archive, "w") as bundle:
            bundle.writestr("index.html", "<html></html>")
            bundle.writestr("quantlab-source-revision.txt", self.revision + "\n")
            bundle.writestr("_next/static/app.css", "body{}")
        self.digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.destination = self.root / "staged"
        self.receipt = self.root / "export.json"
        self.write_receipt()

    def tearDown(self):
        self.temp.cleanup()

    def stage(self, **overrides):
        args = {
            "archive_path": self.archive,
            "archive_sha256": self.digest,
            "source_sha": self.revision,
            "destination": self.destination,
        }
        args.update(overrides)
        stage_export(**args)

    def fingerprint(self):
        digest = hashlib.sha256()
        files = sorted(
            (path for path in self.destination_source.rglob("*") if path.is_file()),
            key=lambda path: path.relative_to(self.destination_source).as_posix(),
        )
        for path in files:
            relative = path.relative_to(self.destination_source).as_posix().encode("utf-8")
            digest.update(len(relative).to_bytes(8, "big"))
            digest.update(relative)
            digest.update(path.read_bytes())
        return len(files), digest.hexdigest()

    @property
    def destination_source(self):
        return self.root / "source"

    def write_receipt(self, **overrides):
        self.destination_source.mkdir(exist_ok=True)
        (self.destination_source / "index.html").write_text("<html></html>")
        (self.destination_source / "quantlab-source-revision.txt").write_text(
            self.revision + "\n"
        )
        (self.destination_source / "_next/static").mkdir(parents=True, exist_ok=True)
        (self.destination_source / "_next/static/app.css").write_text("body{}")
        file_count, source_sha256 = self.fingerprint()
        receipt = {
            "source_revision": self.revision,
            "source_sha256": source_sha256,
            "archive": self.archive.name,
            "archive_sha256": self.digest,
            "file_count": file_count,
        }
        receipt.update(overrides)
        self.receipt.write_text(json.dumps(receipt), encoding="utf-8")

    def test_stages_verified_flat_colab_archive(self):
        self.stage()
        self.assertEqual((self.destination / "index.html").read_text(), "<html></html>")
        self.assertEqual(
            (self.destination / "_next/static/app.css").read_text(), "body{}"
        )

    def test_stages_verified_export_with_64_character_git_sha(self):
        self.revision = "b" * 64
        with zipfile.ZipFile(self.archive, "w") as bundle:
            bundle.writestr("index.html", "<html></html>")
            bundle.writestr("quantlab-source-revision.txt", self.revision + "\n")
            bundle.writestr("_next/static/app.css", "body{}")
        self.digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.write_receipt()

        self.assertEqual(
            stage_from_receipt(self.archive, self.receipt, self.destination), self.revision
        )
        self.assertEqual(
            (self.destination / "quantlab-source-revision.txt").read_text(),
            self.revision + "\n",
        )

    def test_stages_archive_from_colab_receipt_and_checks_content_fingerprint(self):
        self.assertEqual(
            stage_from_receipt(self.archive, self.receipt, self.destination), self.revision
        )
        self.assertEqual((self.destination / "index.html").read_text(), "<html></html>")

    def test_receipt_staged_export_builds_a_valid_macos_package(self):
        package = self.root / "QuantLab-macos-arm64.tar.gz"
        staged = self.root / "receipt-staged-export"
        uv = self.root / "uv"
        uv.write_text("#!/bin/sh\necho 'uv 0.11.14 (aarch64-apple-darwin)'\n", encoding="utf-8")
        uv.chmod(0o755)
        self.assertEqual(stage_from_receipt(self.archive, self.receipt, staged), self.revision)

        package_module = runpy.run_path(str(PACKAGE_SCRIPT))
        package_globals = package_module["main"].__globals__
        real_subprocess_run = subprocess.run

        def package_command(*command):
            if command[0] == "git":
                if "status" in command:
                    return ""
                if "rev-parse" in command:
                    return self.revision
                if "show" in command:
                    return "1"
            if command[0] == "file":
                return "Mach-O 64-bit arm64"
            if command[0] == str(uv):
                return "uv 0.11.14"
            raise AssertionError(command)

        def package_subprocess_run(command, *args, **kwargs):
            if command[:4] == ["git", "-C", str(PACKAGE_SCRIPT.parents[1]), "archive"]:
                source = io.BytesIO()
                with tarfile.open(fileobj=source, mode="w") as archive:
                    payload = b"# package source fixture\n"
                    entry = tarfile.TarInfo("README.md")
                    entry.size = len(payload)
                    archive.addfile(entry, io.BytesIO(payload))
                return subprocess.CompletedProcess(command, 0, source.getvalue(), b"")
            return real_subprocess_run(command, *args, **kwargs)

        with (
            patch.dict(package_globals, {"run": package_command}),
            patch.object(package_module["platform"], "system", return_value="Darwin"),
            patch.object(package_module["platform"], "machine", return_value="arm64"),
            patch.dict(package_module["os"].environ, {"UV_BIN": str(uv)}),
            patch.object(package_module["subprocess"], "run", side_effect=package_subprocess_run),
            patch.object(sys, "argv", [str(PACKAGE_SCRIPT), str(staged), str(package)]),
        ):
            package_module["main"]()

        extracted = self.root / "extracted"
        with tarfile.open(package, "r:gz") as archive:
            archive.extractall(extracted, filter="data")
        release_root = extracted / "QuantLab"
        manifest = MANIFEST_VALIDATOR(release_root)
        self.assertEqual(manifest["source_commit"], self.revision)
        self.assertEqual(
            (release_root / "apps/web/out/index.html").read_bytes(),
            (staged / "index.html").read_bytes(),
        )
        self.assertEqual(
            (release_root / "apps/web/out/_next/static/app.css").read_bytes(),
            (staged / "_next/static/app.css").read_bytes(),
        )

    def test_receipt_import_rejects_archive_and_content_mismatches_and_cleans_stage(self):
        failures = (
            ({"archive": "other.zip"}, "filename"),
            ({"archive_sha256": "0" * 64}, "archive SHA-256"),
            ({"source_revision": "b" * 40}, "source revision"),
            ({"source_sha256": "0" * 64}, "content SHA-256"),
            ({"file_count": 4}, "file count"),
        )
        for fields, message in failures:
            with self.subTest(fields=fields):
                self.write_receipt(**fields)
                with self.assertRaisesRegex(ValueError, message):
                    stage_from_receipt(self.archive, self.receipt, self.destination)
                self.assertFalse(self.destination.exists())

    def test_receipt_import_rejects_path_and_duplicate_fields(self):
        self.write_receipt(archive="../export.zip")
        with self.assertRaisesRegex(ValueError, "filename"):
            stage_from_receipt(self.archive, self.receipt, self.destination)
        duplicate_revision = (
            '{"source_revision":"'
            + self.revision
            + '","source_revision":"'
            + self.revision
            + '"}'
        )
        self.receipt.write_text(duplicate_revision)
        with self.assertRaisesRegex(ValueError, "duplicate receipt field"):
            stage_from_receipt(self.archive, self.receipt, self.destination)

    def test_cli_accepts_receipt_and_destination_without_manual_hash_transcription(self):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                str(self.archive),
                str(self.destination),
                "--receipt",
                str(self.receipt),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"for {self.revision}", result.stdout)

    def test_cli_preserves_legacy_explicit_hash_arguments(self):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                str(self.archive),
                self.digest,
                self.revision,
                str(self.destination),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"for {self.revision}", result.stdout)

    def test_rejects_archive_hash_revision_and_existing_destination(self):
        with self.assertRaisesRegex(ValueError, "archive SHA-256"):
            self.stage(archive_sha256="0" * 64)
        with self.assertRaisesRegex(ValueError, "source revision"):
            self.stage(source_sha="b" * 40)
        self.destination.mkdir()
        with self.assertRaises(FileExistsError):
            self.stage()

    def test_rejects_traversal_and_cleans_partial_stage(self):
        with zipfile.ZipFile(self.archive, "w") as bundle:
            bundle.writestr("../outside", "bad")
        self.digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "unsupported ZIP entry"):
            self.stage()
        self.assertFalse(self.destination.exists())
        self.assertFalse((self.root / "outside").exists())

    def test_rejects_too_many_files_and_excessive_expanded_size(self):
        with self.assertRaisesRegex(ValueError, "file-count limit"):
            check_archive_limits(
                [zipfile.ZipInfo("one"), zipfile.ZipInfo("two")], max_files=1
            )
        oversized = zipfile.ZipInfo("large")
        oversized.file_size = 11
        with self.assertRaisesRegex(ValueError, "expanded-size limit"):
            check_archive_limits([oversized], max_bytes=10)


if __name__ == "__main__":
    unittest.main()
