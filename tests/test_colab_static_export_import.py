import hashlib
import runpy
import tempfile
import unittest
import zipfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "import_colab_static_export.py"
stage_export = runpy.run_path(str(SCRIPT))["stage_export"]
check_archive_limits = runpy.run_path(str(SCRIPT))["_check_archive_limits"]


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

    def test_stages_verified_flat_colab_archive(self):
        self.stage()
        self.assertEqual((self.destination / "index.html").read_text(), "<html></html>")
        self.assertEqual(
            (self.destination / "_next/static/app.css").read_text(), "body{}"
        )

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
