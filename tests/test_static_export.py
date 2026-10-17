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

    def test_rejects_missing_srcset_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "index.html").write_text(
                '<img srcset="/images/present.webp 1x, /images/missing.webp 2x">',
                encoding="utf-8",
            )

            result = subprocess.run([sys.executable, SCRIPT, root], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("index.html: missing local asset /images/missing.webp", result.stderr)

    def test_rejects_missing_video_poster(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "index.html").write_text(
                '<video poster="./missing-poster.webp"></video>', encoding="utf-8"
            )

            result = subprocess.run([sys.executable, SCRIPT, root], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(
                "index.html: missing local asset ./missing-poster.webp", result.stderr
            )

    def test_rejects_missing_stylesheet_asset(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stylesheet = root / "_next/static/app.css"
            stylesheet.parent.mkdir(parents=True)
            stylesheet.write_text(
                '@import "./missing-theme.css"; '
                '@font-face { src: url("./missing.woff2") format("woff2"); }',
                encoding="utf-8",
            )
            (root / "index.html").write_text(
                '<link rel="stylesheet" href="/_next/static/app.css">', encoding="utf-8"
            )

            result = subprocess.run([sys.executable, SCRIPT, root], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(
                "_next/static/app.css: missing local asset ./missing.woff2", result.stderr
            )
            self.assertIn(
                "_next/static/app.css: missing local asset ./missing-theme.css", result.stderr
            )

    def test_checks_inline_stylesheet_references(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "index.html").write_text(
                '<div style="background-image: url(./missing.svg)"></div>', encoding="utf-8"
            )

            result = subprocess.run([sys.executable, SCRIPT, root], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("index.html: missing local asset ./missing.svg", result.stderr)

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

    def test_rejects_symlinked_export_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            external = root / "external"
            external.mkdir()
            (external / "index.html").write_text("<main>outside</main>", encoding="utf-8")
            link = root / "out"
            link.symlink_to(external, target_is_directory=True)

            result = subprocess.run([sys.executable, SCRIPT, link], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("static export directory is a symlink", result.stderr)

    def test_rejects_symlinked_export_page(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            external = root / "outside.html"
            external.write_text("<main>outside</main>", encoding="utf-8")
            export = root / "out"
            export.mkdir()
            (export / "index.html").symlink_to(external)

            result = subprocess.run(
                [sys.executable, SCRIPT, export], capture_output=True, text=True
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("index.html: symlink is not allowed", result.stderr)


if __name__ == "__main__":
    unittest.main()
