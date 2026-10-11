import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "validate_static_export.py"


class StaticExportTests(unittest.TestCase):
    def test_accepts_complete_local_page_assets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "_next/static").mkdir(parents=True)
            (root / "_next/static/app.js").write_text("export {};", encoding="utf-8")
            (root / "settings.html").write_text("<main>Settings</main>", encoding="utf-8")
            (root / "index.html").write_text(
                '<script src="/_next/static/app.js"></script><a href="/settings">Settings</a>',
                encoding="utf-8",
            )

            result = subprocess.run([sys.executable, SCRIPT, root], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejects_missing_local_bundle_asset(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "index.html").write_text(
                '<script src="/_next/static/missing.js"></script>', encoding="utf-8"
            )

            result = subprocess.run([sys.executable, SCRIPT, root], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("index.html: missing local asset /_next/static/missing.js", result.stderr)

    def test_rejects_asset_path_escaping_export(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "out"
            root.mkdir()
            (root.parent / "private.js").write_text("secret", encoding="utf-8")
            (root / "index.html").write_text(
                '<script src="../private.js"></script>', encoding="utf-8"
            )

            result = subprocess.run([sys.executable, SCRIPT, root], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("index.html: missing local asset ../private.js", result.stderr)


if __name__ == "__main__":
    unittest.main()
