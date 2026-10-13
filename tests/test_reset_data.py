import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.backup import DATA_DIRS, ROOT_FILES, reset_data
from app.config import Settings
from app.instance_lock import advisory_lock
from app.service import main as service_main


class ResetDataTests(unittest.TestCase):
    def test_reset_removes_managed_files_but_preserves_app_config_and_external_backup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            for directory in DATA_DIRS:
                path = settings.data_dir / directory / "nested" / "file.dat"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(directory.encode())
            for filename in ROOT_FILES:
                (settings.data_dir / filename).write_bytes(filename.encode())
            config = settings.config_dir / "operator.conf"
            config.write_text("keep configuration")
            unrelated = settings.data_dir / "operator-file.txt"
            unrelated.write_text("not managed by QuantLab")
            archive = root / "QuantLab-backup.zip"
            archive.write_bytes(b"external backup")
            seen = []

            result = reset_data(settings, lambda preview: seen.append(preview) or True)

            self.assertIsNotNone(result)
            self.assertEqual(result.file_count, len(DATA_DIRS) + len(ROOT_FILES))
            self.assertEqual(seen, [result])
            self.assertGreater(result.byte_count, 0)
            self.assertEqual(config.read_text(), "keep configuration")
            self.assertEqual(unrelated.read_text(), "not managed by QuantLab")
            self.assertEqual(archive.read_bytes(), b"external backup")
            self.assertTrue(all(not (settings.data_dir / name).exists() for name in DATA_DIRS))
            self.assertTrue(all(not (settings.data_dir / name).exists() for name in ROOT_FILES))

    def test_reset_cancel_leaves_data_untouched(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary) / "data")
            settings.ensure_directories()
            source = settings.market_data_dir / "market.parquet"
            source.write_bytes(b"source bars")

            result = reset_data(settings, lambda _preview: False)

            self.assertIsNone(result)
            self.assertEqual(source.read_bytes(), b"source bars")

    def test_reset_requires_offline_service_locks(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary) / "data")
            settings.ensure_directories()
            source = settings.market_data_dir / "market.parquet"
            source.write_bytes(b"source bars")

            with advisory_lock(settings.config_dir / "instance.lock", blocking=False):
                with self.assertRaisesRegex(RuntimeError, "must be stopped and idle"):
                    reset_data(settings, lambda _preview: True)
            self.assertEqual(source.read_bytes(), b"source bars")

    def test_reset_refuses_symlinks_and_hardlinks_without_following_them(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            outside = root / "outside.dat"
            outside.write_bytes(b"preserve outside")
            (settings.market_data_dir / "linked.dat").symlink_to(outside)

            with self.assertRaisesRegex(RuntimeError, "non-regular data"):
                reset_data(settings, lambda _preview: True)
            self.assertEqual(outside.read_bytes(), b"preserve outside")

            (settings.market_data_dir / "linked.dat").unlink()
            (settings.market_data_dir / "hardlinked.dat").hardlink_to(outside)
            with self.assertRaisesRegex(RuntimeError, "hard-linked"):
                reset_data(settings, lambda _preview: True)
            self.assertEqual(outside.read_bytes(), b"preserve outside")
            self.assertTrue((settings.market_data_dir / "hardlinked.dat").exists())

    def test_reset_refuses_symlinked_configured_data_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "actual-data"
            settings = Settings(target)
            settings.ensure_directories()
            source = settings.market_data_dir / "market.parquet"
            source.write_bytes(b"source bars")
            linked_path = root / "linked-data"
            linked_path.symlink_to(target, target_is_directory=True)
            linked_settings = Settings(target, configured_data_dir=linked_path)

            with self.assertRaisesRegex(
                RuntimeError, "configured data directory cannot be a symlink"
            ):
                reset_data(linked_settings, lambda _preview: True)

            self.assertEqual(source.read_bytes(), b"source bars")

    def test_reset_refuses_a_mounted_managed_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary) / "data")
            settings.ensure_directories()
            source = settings.market_data_dir / "market.parquet"
            source.write_bytes(b"source bars")

            with patch(
                "app.backup._filesystem_identity",
                side_effect=[(1, "root-mount"), (1, "nested-mount")],
            ):
                with self.assertRaisesRegex(RuntimeError, "mounted filesystem"):
                    reset_data(settings, lambda _preview: True)

            self.assertEqual(source.read_bytes(), b"source bars")

    def test_reset_cli_requires_exact_confirmation(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary) / "data")
            settings.ensure_directories()
            database = settings.data_dir / "quantlab.db"
            database.write_bytes(b"paper accounts")
            output = io.StringIO()

            with (
                patch("app.service.Settings.from_env", return_value=settings),
                patch.object(sys, "argv", ["quantlab", "reset-data"]),
                patch("builtins.input", return_value="no"),
                contextlib.redirect_stdout(output),
            ):
                service_main()

            self.assertTrue(database.exists())
            self.assertIn("reset cancelled", output.getvalue())

            with (
                patch("app.service.Settings.from_env", return_value=settings),
                patch.object(sys, "argv", ["quantlab", "reset-data"]),
                patch("builtins.input", return_value="DELETE QUANTLAB DATA"),
                contextlib.redirect_stdout(output),
            ):
                service_main()

            self.assertFalse(database.exists())
            self.assertIn("removed 1 files", output.getvalue())


if __name__ == "__main__":
    unittest.main()
