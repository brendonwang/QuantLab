import hashlib
import io
import runpy
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "package_macos.py"
PACKAGE_HELPERS = runpy.run_path(str(SCRIPT))
matches_source_revision = PACKAGE_HELPERS["matches_source_revision"]
write_package = PACKAGE_HELPERS["write_package"]
archive_source = PACKAGE_HELPERS["archive_source"]
blocked_path = PACKAGE_HELPERS["blocked_path"]
copy_export_file = PACKAGE_HELPERS["copy_export_file"]
resolve_output_path = PACKAGE_HELPERS["resolve_output_path"]
validate_package = PACKAGE_HELPERS["validate_package"]


class MacOSPackageTests(unittest.TestCase):
    def test_source_archive_excludes_nested_artifacts_but_keeps_runtime_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
            subprocess.run(
                ["git", "-C", str(root), "config", "user.name", "Package test"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(root), "config", "user.email", "package-test@example.invalid"],
                check=True,
            )
            for relative, contents in {
                "apps/api/app/main.py": "runtime source",
                "apps/api/artifacts/runtime.json": "runtime artifact",
                "scripts/package_macos.py": "packager source",
                "artifacts/verification/nested/evidence.zip": "old release package",
            }.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(contents, encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(root), "commit", "-m", "fixture"],
                check=True,
                capture_output=True,
            )
            revision = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

            source_tar = archive_source(root, revision)
            with tarfile.open(fileobj=io.BytesIO(source_tar), mode="r:") as archive:
                members = {member.name for member in archive.getmembers()}

            self.assertIn("apps/api/app/main.py", members)
            self.assertIn("apps/api/artifacts/runtime.json", members)
            self.assertIn("scripts/package_macos.py", members)
            self.assertFalse(
                any(path == "artifacts" or path.startswith("artifacts/") for path in members)
            )

    def test_package_path_filter_only_allows_root_env_example(self):
        from pathlib import PurePosixPath

        self.assertFalse(blocked_path(PurePosixPath(".env.example")))
        self.assertTrue(blocked_path(PurePosixPath("nested/.env.example")))
        self.assertTrue(blocked_path(PurePosixPath("nested/.env.production")))

    def test_frontend_source_marker_must_match_exact_revision_and_be_regular(self):
        revision = "a" * 40
        with tempfile.TemporaryDirectory() as directory:
            export = Path(directory)
            marker = export / "quantlab-source-revision.txt"
            self.assertFalse(matches_source_revision(export, revision))

            marker.write_text(revision + "\n", encoding="ascii")
            self.assertTrue(matches_source_revision(export, revision))

            marker.write_text("b" * 40 + "\n", encoding="ascii")
            self.assertFalse(matches_source_revision(export, revision))

            marker.unlink()
            target = export / "revision"
            target.write_text(revision + "\n", encoding="ascii")
            marker.symlink_to(target)
            self.assertFalse(matches_source_revision(export, revision))

    def test_package_ignores_symlink_at_predictable_temporary_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage = root / "stage"
            stage.mkdir()
            nested = stage / "nested"
            nested.mkdir()
            (nested / "file.txt").write_text("package", encoding="utf-8")
            output = root / "release.tar.gz"
            target = root / "protected.txt"
            target.write_text("keep", encoding="utf-8")
            (root / "release.tar.gz.tmp").symlink_to(target)

            write_package(stage, output, 1)

            self.assertEqual(target.read_text(encoding="utf-8"), "keep")
            with tarfile.open(output, "r:gz") as archive:
                self.assertEqual(
                    archive.extractfile("QuantLab/nested/file.txt").read(), b"package"
                )

    def test_package_rejects_symlink_output_without_replacing_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "release.tar.gz"
            target = root / "protected.txt"
            target.write_text("keep", encoding="utf-8")
            output.symlink_to(target)

            with self.assertRaisesRegex(ValueError, "output archive must not be a symlink"):
                resolve_output_path(output)

            self.assertTrue(output.is_symlink())
            self.assertEqual(target.read_text(encoding="utf-8"), "keep")

    def test_package_rejects_existing_directory_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "release.tar.gz"
            output.mkdir()

            with self.assertRaisesRegex(ValueError, "regular file"):
                resolve_output_path(output)

            self.assertTrue(output.is_dir())

    def test_corrupt_package_is_not_replaced_and_temporary_is_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage = root / "stage"
            stage.mkdir()
            (stage / "file.txt").write_bytes(b"package")
            output = root / "release.tar.gz"
            output.write_bytes(b"existing release")

            def corrupt_then_validate(staged, package):
                with package.open("r+b") as archive:
                    archive.seek(-8, 2)
                    crc = archive.read(1)
                    archive.seek(-8, 2)
                    archive.write(bytes([crc[0] ^ 1]))
                validate_package(staged, package)

            with patch.dict(write_package.__globals__, {"validate_package": corrupt_then_validate}):
                with self.assertRaises(OSError):
                    write_package(stage, output, 1)

            self.assertEqual(output.read_bytes(), b"existing release")
            self.assertEqual(list(root.glob(f".{output.name}.*.tmp")), [])

    def test_cli_rejects_symlink_output_before_replacing_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            export = root / "export"
            export.mkdir()
            revision = "a" * 40
            (export / "quantlab-source-revision.txt").write_text(
                revision + "\n", encoding="ascii"
            )
            output = root / "release.tar.gz"
            target = root / "protected.txt"
            target.write_text("keep", encoding="utf-8")
            output.symlink_to(target)
            uv = root / "uv"
            uv.touch()
            uv.chmod(0o755)

            def fake_run(*command):
                if command[0] == "git":
                    return {"status": "", "rev-parse": revision, "show": "1"}[command[3]]
                if command[0] == "file":
                    return "Mach-O 64-bit arm64"
                if command[0] == str(uv):
                    return "uv 0.11.14"
                raise AssertionError(command)

            with (
                patch.dict(PACKAGE_HELPERS, {"run": fake_run}),
                patch.object(PACKAGE_HELPERS["platform"], "system", return_value="Darwin"),
                patch.object(PACKAGE_HELPERS["platform"], "machine", return_value="arm64"),
                patch.object(PACKAGE_HELPERS["subprocess"], "run"),
                patch.dict(PACKAGE_HELPERS["os"].environ, {"UV_BIN": str(uv)}),
                patch.object(sys, "argv", [str(SCRIPT), str(export), str(output)]),
                patch.object(sys, "stderr", io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as error:
                    PACKAGE_HELPERS["main"]()

            self.assertEqual(error.exception.code, 2)
            self.assertTrue(output.is_symlink())
            self.assertEqual(target.read_text(encoding="utf-8"), "keep")

    def test_export_hash_covers_the_bytes_written_to_package(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, target = root / "source.html", root / "package.html"
            source.write_bytes(b"validated export")
            digest = hashlib.sha256()

            copy_export_file(source, target, "index.html", digest)

            expected = hashlib.sha256()
            expected.update(b"index.html\0")
            expected.update(hashlib.sha256(target.read_bytes()).digest())
            self.assertEqual(digest.digest(), expected.digest())
            self.assertEqual(target.read_bytes(), b"validated export")


if __name__ == "__main__":
    unittest.main()
