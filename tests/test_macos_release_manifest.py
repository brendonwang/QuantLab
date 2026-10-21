import hashlib
import json
import os
import runpy
import tempfile
import unittest
from pathlib import Path

VALIDATOR = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts" / "validate_macos_release_manifest.py")
)
ManifestValidationError = VALIDATOR["ManifestValidationError"]
validate_release_manifest = VALIDATOR["validate_release_manifest"]


class MacOSReleaseManifestTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.export = self.root / "apps" / "web" / "out"
        self.export.mkdir(parents=True)
        self.revision = "a" * 40
        (self.export / "quantlab-source-revision.txt").write_text(
            self.revision + "\n", encoding="ascii"
        )
        (self.export / "index.html").write_bytes(b"dashboard")
        self.uv = self.root / "tools" / "uv"
        self.uv.parent.mkdir()
        self.write_uv()
        self.write_manifest()

    def write_uv(self, version="0.11.14"):
        self.uv.write_text(
            f"#!/bin/sh\necho 'uv {version} (aarch64-apple-darwin)'\n", encoding="utf-8"
        )
        self.uv.chmod(0o755)

    def export_digest(self):
        digest = hashlib.sha256()
        for path in sorted(self.export.rglob("*")):
            if path.is_file():
                digest.update(path.relative_to(self.export).as_posix().encode() + b"\0")
                digest.update(hashlib.sha256(path.read_bytes()).digest())
        return digest.hexdigest()

    def write_manifest(self, **overrides):
        manifest = {
            "format": "quantlab-macos-arm64-v1",
            "source_commit": self.revision,
            "static_export_sha256": self.export_digest(),
            "uv_version": "0.11.14",
        }
        manifest.update(overrides)
        (self.root / "release-manifest.json").write_text(
            json.dumps(manifest) + "\n", encoding="utf-8"
        )

    def test_accepts_v1_manifest_and_full_sha1_or_sha256_source_revision(self):
        self.assertEqual(validate_release_manifest(self.root)["source_commit"], self.revision)
        self.revision = "b" * 64
        (self.export / "quantlab-source-revision.txt").write_text(
            self.revision + "\n", encoding="ascii"
        )
        self.write_manifest(source_commit=self.revision)
        self.assertEqual(validate_release_manifest(self.root)["source_commit"], self.revision)

    def test_rejects_mismatched_revision_marker(self):
        (self.export / "quantlab-source-revision.txt").write_text("b" * 40 + "\n")
        with self.assertRaisesRegex(ManifestValidationError, "marker does not match"):
            validate_release_manifest(self.root)

    def test_rejects_tampered_asset_and_manifest_hash(self):
        (self.export / "index.html").write_bytes(b"tampered")
        with self.assertRaisesRegex(
            ManifestValidationError, "static export SHA-256 does not match"
        ):
            validate_release_manifest(self.root)

        self.write_manifest(static_export_sha256="0" * 64)
        with self.assertRaisesRegex(
            ManifestValidationError, "static export SHA-256 does not match"
        ):
            validate_release_manifest(self.root)

    def test_rejects_symlinked_manifest_and_static_export_entry(self):
        manifest = self.root / "release-manifest.json"
        target = self.root / "manifest-target.json"
        manifest.rename(target)
        manifest.symlink_to(target)
        with self.assertRaisesRegex(ManifestValidationError, "regular non-symlink"):
            validate_release_manifest(self.root)

        manifest.unlink()
        target.unlink()
        self.write_manifest()
        (self.root / "outside.html").write_bytes(b"outside")
        (self.export / "linked.html").symlink_to(self.root / "outside.html")
        with self.assertRaisesRegex(ManifestValidationError, "static export contains a symlink"):
            validate_release_manifest(self.root)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires FIFO support")
    def test_rejects_unsupported_static_export_entry(self):
        os.mkfifo(self.export / "pipe")
        with self.assertRaisesRegex(ManifestValidationError, "unsupported entry"):
            validate_release_manifest(self.root)

    def test_rejects_malformed_or_missing_manifest(self):
        manifest = self.root / "release-manifest.json"
        manifest.write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(ManifestValidationError, "valid UTF-8 JSON"):
            validate_release_manifest(self.root)

        manifest.unlink()
        with self.assertRaisesRegex(ManifestValidationError, "missing or unreadable"):
            validate_release_manifest(self.root)

    def test_rejects_duplicate_manifest_fields(self):
        manifest = self.root / "release-manifest.json"
        raw = manifest.read_text(encoding="utf-8")
        raw = raw.replace(
            '"source_commit":', f'"source_commit":"{self.revision}", "source_commit":', 1
        )
        manifest.write_text(raw, encoding="utf-8")
        with self.assertRaisesRegex(ManifestValidationError, "duplicate manifest field"):
            validate_release_manifest(self.root)

    def test_rejects_missing_non_executable_and_symlinked_bundled_uv(self):
        self.uv.unlink()
        with self.assertRaisesRegex(ManifestValidationError, "bundled uv is missing"):
            validate_release_manifest(self.root)

        self.uv.mkdir()
        with self.assertRaisesRegex(ManifestValidationError, "regular executable"):
            validate_release_manifest(self.root)
        self.uv.rmdir()

        self.write_uv()
        self.uv.chmod(0o644)
        with self.assertRaisesRegex(ManifestValidationError, "regular executable"):
            validate_release_manifest(self.root)

        target = self.root / "external-uv"
        self.uv.unlink()
        target.write_text("#!/bin/sh\necho 'uv 0.11.14'\n", encoding="utf-8")
        target.chmod(0o755)
        self.uv.symlink_to(target)
        with self.assertRaisesRegex(ManifestValidationError, "regular executable"):
            validate_release_manifest(self.root)

    def test_rejects_wrong_bundled_uv_version(self):
        self.write_uv("0.11.13")
        with self.assertRaisesRegex(ManifestValidationError, "does not match manifest"):
            validate_release_manifest(self.root)

        self.uv.write_text("#!/bin/sh\nexit 9\n", encoding="utf-8")
        self.uv.chmod(0o755)
        with self.assertRaisesRegex(ManifestValidationError, "cannot verify bundled uv version"):
            validate_release_manifest(self.root)

    def test_installed_app_manifest_validation_allows_removed_bundled_uv(self):
        self.uv.unlink()
        self.assertEqual(
            validate_release_manifest(self.root, installed_app=True)["source_commit"],
            self.revision,
        )

    def test_rejects_extra_fields_invalid_source_sha_and_wrong_uv_version(self):
        self.write_manifest(extra=True)
        with self.assertRaisesRegex(ManifestValidationError, "fields do not match"):
            validate_release_manifest(self.root)

        self.write_manifest(source_commit="A" * 40)
        with self.assertRaisesRegex(ManifestValidationError, "lowercase 40- or 64-character"):
            validate_release_manifest(self.root)

        self.write_manifest(uv_version="0.11.13")
        with self.assertRaisesRegex(ManifestValidationError, "uv_version must be 0.11.14"):
            validate_release_manifest(self.root)


if __name__ == "__main__":
    unittest.main()
