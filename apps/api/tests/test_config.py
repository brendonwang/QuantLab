import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.config import Settings


class SettingsTests(unittest.TestCase):
    def test_explicit_data_directory_is_expanded_and_resolved(self):
        with tempfile.TemporaryDirectory() as home:
            with patch.dict(
                os.environ, {"QUANTLAB_DATA_DIR": "~/QuantLab-data", "HOME": home}, clear=True
            ):
                with patch.object(Path, "home", return_value=Path(home)):
                    settings = Settings.from_env()
            self.assertEqual(settings.data_dir, (Path(home) / "QuantLab-data").resolve())
            self.assertEqual(settings.configured_data_dir, Path(home) / "QuantLab-data")

    def test_configured_data_directory_keeps_lexical_path_for_safe_reset(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "actual-data"
            target.mkdir()
            linked_path = root / "linked-data"
            linked_path.symlink_to(target, target_is_directory=True)
            with patch.dict(os.environ, {"QUANTLAB_DATA_DIR": str(linked_path)}, clear=True):
                settings = Settings.from_env()

            self.assertEqual(settings.data_dir, target.resolve())
            self.assertEqual(settings.configured_data_dir, linked_path)

    def test_storage_rejects_a_symlinked_parent_before_creating_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home = root / "home"
            home.mkdir()
            target = root / "outside"
            target.mkdir()
            (home / "Library").symlink_to(target, target_is_directory=True)
            configured = home / "Library/Application Support/QuantLab"
            with patch.dict(os.environ, {"QUANTLAB_DATA_DIR": str(configured)}, clear=True):
                with patch.object(Path, "home", return_value=home):
                    settings = Settings.from_env()

                with patch.object(Path, "home", return_value=home):
                    with self.assertRaisesRegex(RuntimeError, "refusing symlinked data directory"):
                        settings.ensure_directories()

            self.assertFalse((target / "Application Support").exists())

    def test_storage_rejects_external_symlinked_parent_before_creating_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            home = root / "home"
            home.mkdir()
            target = root / "outside"
            target.mkdir()
            linked_parent = root / "external-link"
            linked_parent.symlink_to(target, target_is_directory=True)
            configured = linked_parent / "new-data"
            with patch.dict(os.environ, {"QUANTLAB_DATA_DIR": str(configured)}, clear=True):
                with patch.object(Path, "home", return_value=home):
                    settings = Settings.from_env()

                with patch.object(Path, "home", return_value=home):
                    with self.assertRaisesRegex(RuntimeError, "refusing symlinked data directory"):
                        settings.ensure_directories()

            self.assertFalse((target / "new-data").exists())

    def test_macos_default_uses_application_support(self):
        with tempfile.TemporaryDirectory() as home:
            with patch.dict(os.environ, {}, clear=True):
                with patch("app.config.sys.platform", "darwin"):
                    with patch.object(Path, "home", return_value=Path(home)):
                        settings = Settings.from_env()
            self.assertEqual(
                settings.data_dir,
                (Path(home) / "Library" / "Application Support" / "QuantLab").resolve(),
            )

    def test_non_macos_default_uses_xdg_data_home(self):
        with patch.dict(os.environ, {"XDG_DATA_HOME": "/tmp/quantlab-data"}, clear=True):
            with patch("app.config.sys.platform", "linux"):
                settings = Settings.from_env()
        self.assertEqual(settings.data_dir, Path("/tmp/quantlab-data/QuantLab").resolve())

    def test_frontend_origins_default_to_production_and_allow_loopback_development(self):
        with patch.dict(os.environ, {}, clear=True):
            settings = Settings.from_env()
        self.assertEqual(settings.frontend_origins, ("http://127.0.0.1:8765",))

        with patch.dict(
            os.environ, {"QUANTLAB_DEV_FRONTEND_ORIGIN": "http://localhost:3000"}, clear=True
        ):
            settings = Settings.from_env()
        self.assertEqual(
            settings.frontend_origins,
            ("http://127.0.0.1:8765", "http://localhost:3000"),
        )

    def test_frontend_origin_rejects_non_loopback_and_ambiguous_values(self):
        for origin in (
            "https://localhost:3000",
            "http://example.com:3000",
            "http://localhost:3000/",
            "http://user@localhost:3000",
        ):
            with patch.dict(os.environ, {"QUANTLAB_DEV_FRONTEND_ORIGIN": origin}, clear=True):
                settings = Settings.from_env()
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                settings.frontend_origins

    def test_storage_directories_are_created_under_configured_root(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            settings.ensure_directories()
            self.assertTrue(settings.database_path.parent.is_dir())
            self.assertTrue(settings.market_data_dir.is_dir())
            self.assertTrue(settings.models_dir.is_dir())
            self.assertTrue(settings.datasets_dir.is_dir())
            self.assertTrue(settings.experiments_dir.is_dir())
            self.assertTrue(settings.backtests_dir.is_dir())
            self.assertTrue(settings.reports_dir.is_dir())
            self.assertTrue(settings.exports_dir.is_dir())
            self.assertTrue(settings.imports_dir.is_dir())
            self.assertTrue(settings.logs_dir.is_dir())
            self.assertTrue(settings.config_dir.is_dir())
            self.assertEqual(settings.database_path.name, "quantlab.db")

    def test_storage_root_and_new_directories_are_private(self):
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary) / "data"
            data_dir.mkdir(mode=0o755)
            data_dir.chmod(0o755)
            settings = Settings(data_dir)

            settings.ensure_directories()

            self.assertEqual(data_dir.stat().st_mode & 0o777, 0o700)
            self.assertEqual(settings.models_dir.stat().st_mode & 0o777, 0o700)


if __name__ == "__main__":
    unittest.main()
