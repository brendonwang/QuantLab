import runpy
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "package_macos.py"
matches_source_revision = runpy.run_path(str(SCRIPT))["matches_source_revision"]


class MacOSPackageTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
