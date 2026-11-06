import json
import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from app.backup import (
    DATA_DIRS,
    MANIFEST,
    _data_root,
    _open_data_file,
    _rename_noreplace,
    _require_same_filesystem,
    _snapshot_managed_entries,
    backup,
    reset_data,
    restore,
)
from app.config import Settings
from app.instance_lock import advisory_lock


class BackupTests(unittest.TestCase):
    def test_backup_syncs_archive_before_publication_and_parent_after(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            archive = root / "backup.zip"
            events = []
            real_fsync = os.fsync
            real_link = os.link

            def record_fsync(fd):
                events.append(("fsync", stat.S_ISDIR(os.fstat(fd).st_mode)))
                real_fsync(fd)

            def record_link(source, destination, **kwargs):
                events.append(("link",))
                real_link(source, destination, **kwargs)

            with (
                patch("app.backup.os.fsync", side_effect=record_fsync),
                patch("app.backup.os.link", side_effect=record_link),
            ):
                backup(settings, archive)

            self.assertEqual(events, [("fsync", False), ("link",), ("fsync", True)])

            failed_archive = root / "failed.zip"
            with patch("app.backup.os.fsync", side_effect=OSError("sync failed")):
                with self.assertRaisesRegex(OSError, "sync failed"):
                    backup(settings, failed_archive)
            self.assertFalse(failed_archive.exists())

            def fail_directory_sync(fd):
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    raise OSError("directory sync failed")
                real_fsync(fd)

            published_archive = root / "published.zip"
            with patch("app.backup.os.fsync", side_effect=fail_directory_sync):
                with self.assertRaisesRegex(OSError, "directory sync failed"):
                    backup(settings, published_archive)
            self.assertTrue(published_archive.is_file())

    def test_roundtrip_preserves_settings_data_and_sqlite_sidecars(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            expected = {
                "quantlab.db": b"sqlite-main",
                "quantlab.db-wal": b"sqlite-wal",
                "quantlab.db-shm": b"sqlite-shm",
                "market-data/market.duckdb": b"duckdb",
                "market-data/prices.parquet": b"parquet",
                "models/model.bin": b"model",
                "datasets/input.csv": b"dataset",
                "experiments/run.json": b"experiment",
                "backtests/result.json": b"backtest",
                "reports/result.html": b"report",
                "exports/output.csv": b"export",
                "imports/source.csv": b"import",
                "logs/service.log": b"log",
            }
            for name, value in expected.items():
                path = settings.data_dir / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(value)
            archive = root / "backup.zip"
            destination = root / "restored"

            backup(settings, archive)
            restore(settings, archive, destination)

            self.assertEqual(
                {name: (destination / name).read_bytes() for name in expected}, expected
            )
            with zipfile.ZipFile(archive) as bundle:
                self.assertIn(MANIFEST, bundle.namelist())
                manifest = json.loads(bundle.read(MANIFEST))
                self.assertEqual(len(manifest["files"]), len(expected))
                self.assertNotIn("config/instance.lock", bundle.namelist())

    def test_restore_syncs_staged_data_before_publication_and_parent_after(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            (settings.models_dir / "model.bin").write_bytes(b"model")
            archive = root / "backup.zip"
            destination = root / "restored"
            backup(settings, archive)

            events = []
            real_fsync = os.fsync
            real_rename = _rename_noreplace

            def record_fsync(fd):
                kind = "directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file"
                real_fsync(fd)
                events.append(("fsync", kind))

            def record_publish(source, target):
                self.assertEqual(events.count(("fsync", "file")), 1)
                self.assertEqual(events.count(("fsync", "directory")), len(DATA_DIRS) + 1)
                self.assertEqual(events[-1], ("fsync", "directory"))
                events.append(("publish",))
                real_rename(source, target)

            with (
                patch("app.backup.os.fsync", side_effect=record_fsync),
                patch("app.backup._rename_noreplace", side_effect=record_publish),
            ):
                restore(settings, archive, destination)

            self.assertEqual(events[-2:], [("publish",), ("fsync", "directory")])
            self.assertEqual(events.count(("fsync", "directory")), len(DATA_DIRS) + 2)

    def test_restore_directory_sync_failure_does_not_publish_staged_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            (settings.models_dir / "model.bin").write_bytes(b"model")
            archive = root / "backup.zip"
            destination = root / "restored"
            backup(settings, archive)

            real_fsync = os.fsync

            def fail_stage_directory_sync(fd):
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    raise OSError("restore directory sync failed")
                real_fsync(fd)

            with patch("app.backup.os.fsync", side_effect=fail_stage_directory_sync):
                with self.assertRaisesRegex(OSError, "restore directory sync failed"):
                    restore(settings, archive, destination)

            self.assertFalse(destination.exists())
            self.assertEqual(list(root.glob(".restored.restore-*")), [])

    def test_restore_reports_parent_sync_failure_after_publication(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            (settings.models_dir / "model.bin").write_bytes(b"model")
            archive = root / "backup.zip"
            destination = root / "restored"
            backup(settings, archive)

            published = False
            real_fsync = os.fsync
            real_rename = _rename_noreplace

            def fail_parent_sync(fd):
                if published and stat.S_ISDIR(os.fstat(fd).st_mode):
                    raise OSError("parent directory sync failed")
                real_fsync(fd)

            def record_publish(source, target):
                nonlocal published
                real_rename(source, target)
                published = True

            with (
                patch("app.backup.os.fsync", side_effect=fail_parent_sync),
                patch("app.backup._rename_noreplace", side_effect=record_publish),
            ):
                with self.assertRaisesRegex(
                    RuntimeError,
                    "restore was published, but the destination directory could not be synced",
                ):
                    restore(settings, archive, destination)

            self.assertEqual((destination / "models/model.bin").read_bytes(), b"model")

    def test_backup_refuses_a_live_instance_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            archive = root / "backup.zip"
            with advisory_lock(settings.config_dir / "instance.lock", blocking=False):
                with self.assertRaisesRegex(RuntimeError, "must be stopped"):
                    backup(settings, archive)
            self.assertFalse(archive.exists())

    def test_restore_refuses_a_live_instance_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            source = settings.models_dir / "model.bin"
            source.write_bytes(b"model")
            archive = root / "backup.zip"
            backup(settings, archive)
            destination = root / "restored"

            with advisory_lock(settings.config_dir / "instance.lock", blocking=False):
                with self.assertRaisesRegex(RuntimeError, "must be stopped"):
                    restore(settings, archive, destination)

            self.assertFalse(destination.exists())

    def test_backup_rejects_symlinked_configured_data_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data = root / "data"
            data.mkdir()
            (data / "models").mkdir()
            (data / "models/model.bin").write_bytes(b"model")
            link = root / "linked-data"
            link.symlink_to(data, target_is_directory=True)
            settings = Settings(data, configured_data_dir=link)
            archive = root / "backup.zip"

            with self.assertRaisesRegex(RuntimeError, "cannot be a symlink"):
                backup(settings, archive)

            self.assertFalse(archive.exists())

    def test_backup_rejects_symlinked_configured_data_ancestor(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home = root / "home"
            home.mkdir()
            target = root / "external-data"
            target.mkdir()
            (home / "Library").symlink_to(target, target_is_directory=True)
            configured = home / "Library" / "Application Support" / "QuantLab"
            settings = Settings(configured.resolve(), configured_data_dir=configured)
            archive = root / "backup.zip"

            with self.assertRaisesRegex(RuntimeError, "refusing symlinked data directory"):
                backup(settings, archive)

            self.assertFalse(archive.exists())

    def test_reset_rejects_symlinked_configured_data_ancestor_without_removing_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home = root / "home"
            home.mkdir()
            target = root / "external-data"
            managed_dir = target / "Application Support" / "QuantLab"
            model = managed_dir / "models/model.bin"
            model.parent.mkdir(parents=True)
            model.write_bytes(b"preserve")
            (home / "Library").symlink_to(target, target_is_directory=True)
            configured = home / "Library" / "Application Support" / "QuantLab"
            settings = Settings(configured.resolve(), configured_data_dir=configured)
            confirmations = []

            with self.assertRaisesRegex(RuntimeError, "refusing symlinked data directory"):
                reset_data(settings, lambda preview: confirmations.append(preview) or True)

            self.assertEqual(confirmations, [])
            self.assertEqual(model.read_bytes(), b"preserve")

    def test_backup_rejects_source_symlink_outside_data_dir(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            outside = root / "outside.txt"
            outside.write_text("do not archive")
            (settings.models_dir / "external.txt").symlink_to(outside)
            archive = root / "backup.zip"

            with self.assertRaisesRegex(RuntimeError, "non-regular data"):
                backup(settings, archive)
            self.assertFalse(archive.exists())

    def test_backup_rejects_managed_directory_on_different_mount(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            archive = root / "backup.zip"

            with patch(
                "app.backup._filesystem_identity",
                side_effect=[(1, "root-mount"), (1, "other-mount")],
            ):
                with self.assertRaisesRegex(RuntimeError, "crosses a mounted filesystem"):
                    backup(settings, archive)

            self.assertFalse(archive.exists())

    def test_same_mount_accepts_overlay_device_difference(self):
        with patch("app.backup._filesystem_identity", return_value=(48, "946")):
            _require_same_filesystem((46, "946"), 1, "market-data/market.parquet")

    def test_backup_rejects_file_hard_linked_outside_data_dir(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            outside = root / "outside.txt"
            outside.write_text("outside data")
            (settings.models_dir / "linked.txt").hardlink_to(outside)

            with self.assertRaisesRegex(RuntimeError, "file is hard-linked"):
                backup(settings, root / "backup.zip")

    def test_backup_file_open_does_not_follow_directory_symlink(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            outside = root / "outside"
            outside.mkdir()
            (outside / "secret.txt").write_text("private")
            settings.models_dir.rmdir()
            settings.models_dir.symlink_to(outside, target_is_directory=True)

            with _data_root(settings.data_dir.resolve()) as root_fd:
                with self.assertRaises(OSError):
                    _open_data_file(root_fd, "models/secret.txt")

    def test_backup_refuses_existing_archive_and_archive_inside_data_dir(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            existing = root / "existing.zip"
            existing.write_bytes(b"keep")
            with self.assertRaises(FileExistsError):
                backup(settings, existing)
            with self.assertRaisesRegex(RuntimeError, "inside QUANTLAB_DATA_DIR"):
                backup(settings, settings.data_dir / "backup.zip")
            self.assertEqual(existing.read_bytes(), b"keep")

    def test_backup_rejects_managed_tree_changes_before_publication(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            (settings.models_dir / "model.bin").write_bytes(b"model")
            archive = root / "backup.zip"
            real_snapshot = _snapshot_managed_entries
            calls = 0

            def add_file_after_copy(root_fd, root_identity):
                nonlocal calls
                calls += 1
                if calls == 2:
                    (settings.models_dir / "late.bin").write_bytes(b"late")
                return real_snapshot(root_fd, root_identity)

            with patch("app.backup._snapshot_managed_entries", side_effect=add_file_after_copy):
                with self.assertRaisesRegex(RuntimeError, "managed data changed during backup"):
                    backup(settings, archive)

            self.assertFalse(archive.exists())

    def test_backup_rejects_same_size_file_mutation_before_publication(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            model = settings.models_dir / "model.bin"
            model.write_bytes(b"good")
            archive = root / "backup.zip"
            real_snapshot = _snapshot_managed_entries
            calls = 0

            def mutate_after_copy(root_fd, root_identity):
                nonlocal calls
                calls += 1
                if calls == 2:
                    model.write_bytes(b"evil")
                return real_snapshot(root_fd, root_identity)

            with patch("app.backup._snapshot_managed_entries", side_effect=mutate_after_copy):
                with self.assertRaisesRegex(RuntimeError, "managed data changed during backup"):
                    backup(settings, archive)

            self.assertFalse(archive.exists())

    def test_backup_refuses_symlink_archive_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            target = root / "outside.zip"
            archive = root / "backup.zip"
            archive.symlink_to(target)

            with self.assertRaisesRegex(RuntimeError, "cannot be a symlink"):
                backup(settings, archive)

            self.assertFalse(target.exists())
            self.assertTrue(archive.is_symlink())

    def test_backup_preserves_staging_directory_creation_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            archive = root / "backup.zip"

            with patch("app.backup.os.mkdir", side_effect=PermissionError("stage denied")):
                with self.assertRaisesRegex(PermissionError, "stage denied"):
                    backup(settings, archive)

            self.assertFalse(archive.exists())
            self.assertEqual(list(root.glob(".backup.zip.*.tmp")), [])

    def test_backup_does_not_publish_replaced_staging_path_or_follow_its_symlink(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            target = root / "keep.txt"
            target.write_bytes(b"preserve")
            archive = root / "backup.zip"
            real_zipfile = zipfile.ZipFile

            def replace_staging_path(file, *args, **kwargs):
                staging = next(root.glob(".backup.zip.*.tmp")) / "archive.zip"
                staging.unlink()
                staging.symlink_to(target)
                return real_zipfile(file, *args, **kwargs)

            with patch("app.backup.zipfile.ZipFile", side_effect=replace_staging_path):
                with self.assertRaisesRegex(RuntimeError, "staging file changed"):
                    backup(settings, archive)

            self.assertEqual(target.read_bytes(), b"preserve")
            self.assertFalse(archive.exists())
            self.assertFalse(archive.is_symlink())

    def test_backup_stops_at_archive_member_limit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            archive = root / "too-many.zip"

            with patch("app.backup.MAX_ARCHIVE_MEMBERS", 2):
                with self.assertRaisesRegex(RuntimeError, "too many files and directories"):
                    backup(settings, archive)
            self.assertFalse(archive.exists())

    def test_backup_restore_member_limit_includes_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.data_dir.mkdir()
            settings.config_dir.mkdir()
            settings.models_dir.mkdir()
            model = settings.models_dir / "model.bin"
            model.write_bytes(b"model")
            archive = root / "backup.zip"
            destination = root / "restored"

            with patch("app.backup.MAX_ARCHIVE_MEMBERS", 3):
                backup(settings, archive)
                restore(settings, archive, destination)
                self.assertEqual((destination / "models/model.bin").read_bytes(), b"model")

                (settings.models_dir / "extra.bin").write_bytes(b"extra")
                rejected_archive = root / "too-many.zip"
                with self.assertRaisesRegex(RuntimeError, "too many files and directories"):
                    backup(settings, rejected_archive)
                self.assertFalse(rejected_archive.exists())

    def test_restore_enforces_total_size_limit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            (settings.models_dir / "model.bin").write_bytes(b"four")
            archive = root / "backup.zip"
            backup(settings, archive)
            destination = root / "restored"

            with patch("app.backup.MAX_RESTORE_BYTES", 3):
                with self.assertRaisesRegex(RuntimeError, "100 GiB restore limit"):
                    restore(settings, archive, destination)
            self.assertFalse(destination.exists())

    def test_corrupt_and_traversal_archives_leave_destination_absent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            source = settings.models_dir / "model.bin"
            source.write_bytes(b"good")
            valid = root / "valid.zip"
            backup(settings, valid)
            with zipfile.ZipFile(valid) as bundle:
                members = {name: bundle.read(name) for name in bundle.namelist()}
            manifest = json.loads(members[MANIFEST])
            record = next(item for item in manifest["files"] if item["path"] == "models/model.bin")

            corrupt = root / "corrupt.zip"
            members["models/model.bin"] = b"bad!"
            with zipfile.ZipFile(corrupt, "w") as bundle:
                for name, value in members.items():
                    bundle.writestr(name, value)
            corrupt_destination = root / "corrupt-destination"
            with self.assertRaisesRegex(RuntimeError, "SHA-256 or size mismatch"):
                restore(settings, corrupt, corrupt_destination)
            self.assertFalse(corrupt_destination.exists())

            traversal = root / "traversal.zip"
            record["path"] = "../escaped"
            with zipfile.ZipFile(traversal, "w") as bundle:
                bundle.writestr("../escaped", b"bad")
                bundle.writestr(MANIFEST, json.dumps(manifest))
            traversal_destination = root / "traversal-destination"
            with self.assertRaisesRegex(RuntimeError, "unsafe archive member"):
                restore(settings, traversal, traversal_destination)
            self.assertFalse(traversal_destination.exists())
            self.assertFalse((root / "escaped").exists())

    def test_restore_refuses_existing_destination(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            archive = root / "backup.zip"
            backup(settings, archive)
            destination = root / "existing"
            destination.mkdir()
            marker = destination / "keep"
            marker.write_text("preserve")
            with self.assertRaises(FileExistsError):
                restore(settings, archive, destination)
            self.assertEqual(marker.read_text(), "preserve")

    def test_restore_rejects_destination_symlink_created_before_publication(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(root / "data")
            settings.ensure_directories()
            (settings.models_dir / "model.bin").write_bytes(b"model")
            archive = root / "backup.zip"
            backup(settings, archive)
            destination = root / "restored"
            external_target = root / "outside"
            external_target.mkdir()
            marker = external_target / "keep"
            marker.write_bytes(b"preserve")
            real_rename = _rename_noreplace

            def create_symlink_then_publish(source, target):
                target.symlink_to(external_target, target_is_directory=True)
                real_rename(source, target)

            with patch("app.backup._rename_noreplace", side_effect=create_symlink_then_publish):
                with self.assertRaises(FileExistsError):
                    restore(settings, archive, destination)

            self.assertTrue(destination.is_symlink())
            self.assertEqual(destination.resolve(), external_target.resolve())
            self.assertEqual(marker.read_bytes(), b"preserve")
            self.assertEqual(list(root.glob(".restored.restore-*")), [])


if __name__ == "__main__":
    unittest.main()
