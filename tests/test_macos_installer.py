import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install-macos.sh"
RELEASE_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_macos_release.sh"


class MacOSInstallerTests(unittest.TestCase):
    def test_production_acceptance_requires_a_colab_static_export(self):
        environment = os.environ.copy()
        environment.pop("QUANTLAB_STATIC_EXPORT", None)
        environment["QUANTLAB_REQUIRE_STATIC_EXPORT"] = "1"
        result = subprocess.run(
            ["/bin/sh", RELEASE_SCRIPT], capture_output=True, text=True, env=environment
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Set QUANTLAB_STATIC_EXPORT to the current Colab build", result.stderr)

    def test_invalid_static_export_fails_before_replacing_installed_app(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            (repo / "scripts").mkdir(parents=True)
            export = repo / "apps/web/out"
            (export / "_next/static").mkdir(parents=True)
            (export / "_next/static/app.css").write_text(
                'body { background-image: url("./missing.svg"); }', encoding="utf-8"
            )
            (export / "index.html").write_text(
                '<link rel="stylesheet" href="/_next/static/app.css">', encoding="utf-8"
            )
            (repo / "scripts/validate_static_export.py").write_text(
                (SCRIPT.parents[0] / "validate_static_export.py").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            (repo / "tools").mkdir()
            uv = repo / "tools/uv"
            uv.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            uv.chmod(0o755)
            script = repo / "scripts/install-macos.sh"
            script.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")

            bin_dir = root / "bin"
            bin_dir.mkdir()
            for name, body in {
                "uname": '#!/bin/sh\ncase "$1" in -s) echo Darwin;; -m) echo arm64;; esac\n',
                "brew": '#!/bin/sh\n[ "$1" = list ] && echo "libomp 1.0"\n',
                "rsync": '#!/bin/sh\ntouch "$RSYNC_MARKER"\n',
            }.items():
                tool = bin_dir / name
                tool.write_text(body, encoding="utf-8")
                tool.chmod(0o755)

            home = root / "home"
            app = home / "Library/Application Support/QuantLab/app"
            app.mkdir(parents=True)
            sentinel = app / "keep.txt"
            sentinel.write_text("existing install", encoding="utf-8")
            marker = root / "rsync-called"
            result = subprocess.run(
                ["/bin/sh", script],
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "HOME": str(home),
                    "PATH": f"{bin_dir}:/usr/bin:/bin",
                    "RSYNC_MARKER": str(marker),
                },
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("missing local asset ./missing.svg", result.stderr)
            self.assertFalse(marker.exists())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "existing install")

    def test_missing_libomp_fails_before_installation(self):
        with tempfile.TemporaryDirectory() as directory:
            bin_dir = Path(directory)
            uname = bin_dir / "uname"
            uname.write_text(
                '#!/bin/sh\ncase "$1" in -s) echo Darwin;; -m) echo arm64;; esac\n',
                encoding="utf-8",
            )
            uname.chmod(0o755)
            brew = bin_dir / "brew"
            brew.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            brew.chmod(0o755)

            result = subprocess.run(
                ["/bin/sh", SCRIPT],
                capture_output=True,
                text=True,
                env={**os.environ, "PATH": str(bin_dir)},
            )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("brew install libomp", result.stderr)
        self.assertNotIn("Missing uv", result.stderr)

    def test_symlink_app_destination_fails_before_rsync(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            (repo / "scripts").mkdir(parents=True)
            (repo / "apps/web/out").mkdir(parents=True)
            (repo / "apps/web/out/index.html").write_text("fixture", encoding="utf-8")
            (repo / "scripts/validate_static_export.py").write_text(
                (SCRIPT.parents[0] / "validate_static_export.py").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            (repo / "tools").mkdir()
            uv = repo / "tools/uv"
            uv.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            uv.chmod(0o755)
            script = repo / "scripts/install-macos.sh"
            script.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")

            bin_dir = root / "bin"
            bin_dir.mkdir()
            uname = bin_dir / "uname"
            uname.write_text(
                '#!/bin/sh\ncase "$1" in -s) echo Darwin;; -m) echo arm64;; esac\n',
                encoding="utf-8",
            )
            uname.chmod(0o755)
            brew = bin_dir / "brew"
            brew.write_text(
                '#!/bin/sh\n[ "$1" = list ] && echo "libomp 1.0"\n', encoding="utf-8"
            )
            brew.chmod(0o755)
            rsync = bin_dir / "rsync"
            rsync.write_text('#!/bin/sh\ntouch "$RSYNC_MARKER"\n', encoding="utf-8")
            rsync.chmod(0o755)

            for symlink_component in (
                "Library", "Application Support", "app", "QuantLab", "Applications"
            ):
                home = root / f"home-{symlink_component}"
                home.mkdir()
                support = home / "Library/Application Support"
                app_parent = support / "QuantLab"
                target = root / f"protected-{symlink_component}"
                target.mkdir()
                sentinel = target / "keep.txt"
                sentinel.write_text("keep", encoding="utf-8")
                if symlink_component == "Library":
                    (home / "Library").symlink_to(target, target_is_directory=True)
                elif symlink_component == "Application Support":
                    (home / "Library").mkdir()
                    support.symlink_to(target, target_is_directory=True)
                elif symlink_component == "app":
                    support.mkdir(parents=True)
                    app_parent.mkdir()
                    (app_parent / "app").symlink_to(target, target_is_directory=True)
                elif symlink_component == "QuantLab":
                    support.mkdir(parents=True)
                    app_parent.symlink_to(target, target_is_directory=True)
                else:
                    support.mkdir(parents=True)
                    (home / "Applications").symlink_to(target, target_is_directory=True)
                rsync_marker = root / f"rsync-called-{symlink_component}"

                result = subprocess.run(
                    ["/bin/sh", script],
                    capture_output=True,
                    text=True,
                    env={
                        **os.environ,
                        "HOME": str(home),
                        "PATH": f"{bin_dir}:/usr/bin:/bin",
                        "RSYNC_MARKER": str(rsync_marker),
                    },
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Refusing unsafe app destination", result.stderr)
                self.assertFalse(rsync_marker.exists())
                self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")


if __name__ == "__main__":
    unittest.main()
