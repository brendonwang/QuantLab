import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install-macos.sh"
LAUNCHER = Path(__file__).resolve().parents[1] / "scripts" / "quantlab"
RELEASE_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_macos_release.sh"


def write_release_manifest(root: Path) -> None:
    export = root / "apps/web/out"
    revision = "a" * 40
    (export / "quantlab-source-revision.txt").write_text(revision + "\n", encoding="ascii")
    digest = hashlib.sha256()
    for path in sorted(export.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(export).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    (root / "release-manifest.json").write_text(
        json.dumps(
            {
                "format": "quantlab-macos-arm64-v1",
                "source_commit": revision,
                "static_export_sha256": digest.hexdigest(),
                "uv_version": "0.11.14",
            }
        ),
        encoding="utf-8",
    )


class MacOSInstallerTests(unittest.TestCase):
    def test_release_python_discovery_includes_uv_sync_system_path_and_rejects_venvs(self):
        source = RELEASE_SCRIPT.read_text(encoding="utf-8")
        self.assertIn('SYSTEM_BIN_PATH="$(brew --prefix)/bin:/usr/local/bin:', source)
        self.assertIn("python find --no-project --system 3.12", source)
        self.assertIn('"$ROOT"/*|*/.venv/*|*/venv/*)', source)

    def test_release_acceptance_hides_extracted_package_before_launch(self):
        source = RELEASE_SCRIPT.read_text(encoding="utf-8")
        hide_package = source.index('mv "$TEST_ROOT/package" "$TEST_ROOT/package-unavailable"')
        installed_launch = source.index('"$APP/scripts/quantlab" start')
        self.assertLess(hide_package, installed_launch)
        self.assertIn('test ! -e "$SOURCE"', source[hide_package:installed_launch])

    def test_launcher_ignores_external_pythonpath(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            launcher = root / "scripts/quantlab"
            launcher.parent.mkdir()
            launcher.write_text(LAUNCHER.read_text(encoding="utf-8"), encoding="utf-8")
            launcher.chmod(0o755)
            python = root / ".venv/bin/python"
            python.parent.mkdir(parents=True)
            python.write_text('#!/bin/sh\nprintf "%s\\n" "$PYTHONPATH"\n', encoding="utf-8")
            python.chmod(0o755)
            (root / "apps/api").mkdir(parents=True)
            (root / "packages/quantlab_core/src").mkdir(parents=True)

            result = subprocess.run(
                [launcher, "status"],
                capture_output=True,
                text=True,
                env={**os.environ, "PYTHONPATH": "/unrelated/modules"},
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(), f"{root}/apps/api:{root}/packages/quantlab_core/src"
        )

    def test_production_acceptance_requires_a_colab_static_export(self):
        environment = os.environ.copy()
        environment.pop("QUANTLAB_STATIC_EXPORT", None)
        environment["QUANTLAB_REQUIRE_STATIC_EXPORT"] = "1"
        result = subprocess.run(
            ["/bin/sh", RELEASE_SCRIPT], capture_output=True, text=True, env=environment
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Set QUANTLAB_STATIC_EXPORT to the current Colab build", result.stderr)

    def test_checkout_installer_rejects_stale_colab_export_before_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            export = repo / "apps/web/out"
            export.mkdir(parents=True)
            (export / "index.html").write_text("<html></html>", encoding="utf-8")
            (export / "quantlab-source-revision.txt").write_text("b" * 40 + "\n", encoding="ascii")
            (repo / ".git").mkdir()
            (repo / "scripts").mkdir()
            script = repo / "scripts/install-macos.sh"
            script.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
            tools = repo / "tools"
            tools.mkdir()
            (tools / "uv").write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
            (tools / "uv").chmod(0o755)

            bin_dir = root / "bin"
            bin_dir.mkdir()
            for name, body in {
                "uname": '#!/bin/sh\ncase "$1" in -s) echo Darwin;; -m) echo arm64;; esac\n',
                "brew": '#!/bin/sh\n[ "$1" = list ] && echo "libomp 1.0"\n',
                "git": "#!/bin/sh\necho " + "a" * 40 + "\n",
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
            self.assertIn("source revision does not match", result.stderr)
            self.assertFalse(marker.exists())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "existing install")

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
            uv.write_text(
                f"#!{sys.executable}\n"
                "import subprocess, sys\n"
                "assert sys.argv[1:5] == ['run', '--no-project', '--python', '3.12']\n"
                "assert sys.argv[5] == 'python'\n"
                "raise SystemExit(subprocess.call([sys.executable, *sys.argv[6:]]))\n",
                encoding="utf-8",
            )
            uv.chmod(0o755)
            script = repo / "scripts/install-macos.sh"
            script.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")

            bin_dir = root / "bin"
            bin_dir.mkdir()
            for name, body in {
                "uname": '#!/bin/sh\ncase "$1" in -s) echo Darwin;; -m) echo arm64;; esac\n',
                "brew": '#!/bin/sh\n[ "$1" = list ] && echo "libomp 1.0"\n',
                "rsync": '#!/bin/sh\ntouch "$RSYNC_MARKER"\n',
                "python3": "#!/bin/sh\necho system python3 must not run >&2\nexit 97\n",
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

    def test_running_service_pid_prevents_app_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            (repo / "scripts").mkdir(parents=True)
            export = repo / "apps/web/out"
            export.mkdir(parents=True)
            (export / "index.html").write_text("<html></html>", encoding="utf-8")
            (repo / "scripts/validate_static_export.py").write_text(
                (SCRIPT.parents[0] / "validate_static_export.py").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            (repo / "scripts/validate_macos_release_manifest.py").write_text(
                (SCRIPT.parents[0] / "validate_macos_release_manifest.py").read_text(
                    encoding="utf-8"
                ),
                encoding="utf-8",
            )
            write_release_manifest(repo)
            tools = repo / "tools"
            tools.mkdir()
            uv = tools / "uv"
            uv.write_text(
                f"#!{sys.executable}\n"
                "import subprocess, sys\n"
                "raise SystemExit(subprocess.call([sys.executable, *sys.argv[6:]]))\n",
                encoding="utf-8",
            )
            uv.chmod(0o755)
            script = repo / "scripts/install-macos.sh"
            script.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")

            bin_dir = root / "bin"
            bin_dir.mkdir()
            for name, body in {
                "uname": '#!/bin/sh\ncase "$1" in -s) echo Darwin;; -m) echo arm64;; esac\n',
                "brew": '#!/bin/sh\n[ "$1" = list ] && echo "libomp 1.0"\n',
                "ps": '#!/bin/sh\necho "$SERVICE_PID"\n',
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
            pid_file = home / "Library/Application Support/QuantLab/config/service.pid"
            pid_file.parent.mkdir(parents=True)
            pid_file.write_text(f"{os.getpid()}\n", encoding="ascii")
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
                    "SERVICE_PID": str(os.getpid()),
                },
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("while service PID", result.stderr)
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

    def test_release_manifest_rejects_tampered_static_export_before_rsync(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            export = repo / "apps/web/out"
            export.mkdir(parents=True)
            index = export / "index.html"
            index.write_text("<html>packaged</html>", encoding="utf-8")
            (repo / "scripts").mkdir()
            write_release_manifest(repo)
            index.write_text("<html>modified after packaging</html>", encoding="utf-8")
            for name in (
                "validate_static_export.py",
                "validate_macos_release_manifest.py",
            ):
                source = SCRIPT.parents[0] / name
                (repo / "scripts" / name).write_text(
                    source.read_text(encoding="utf-8"), encoding="utf-8"
                )
            tools = repo / "tools"
            tools.mkdir()
            uv = tools / "uv"
            uv.write_text(
                f"#!{sys.executable}\n"
                "import subprocess, sys\n"
                "raise SystemExit(subprocess.call([sys.executable, *sys.argv[6:]]))\n",
                encoding="utf-8",
            )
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
            self.assertIn("static export SHA-256 does not match release manifest", result.stderr)
            self.assertFalse(marker.exists())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "existing install")

    def test_symlink_app_destination_fails_before_rsync(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            (repo / "scripts").mkdir(parents=True)
            (repo / "apps/web/out").mkdir(parents=True)
            (repo / "apps/web/out/index.html").write_text("fixture", encoding="utf-8")
            write_release_manifest(repo)
            (repo / "scripts/validate_static_export.py").write_text(
                (SCRIPT.parents[0] / "validate_static_export.py").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            (repo / "scripts/validate_macos_release_manifest.py").write_text(
                (SCRIPT.parents[0] / "validate_macos_release_manifest.py").read_text(
                    encoding="utf-8"
                ),
                encoding="utf-8",
            )
            (repo / "tools").mkdir()
            uv = repo / "tools/uv"
            uv.write_text(
                f"#!{sys.executable}\n"
                "import subprocess, sys\n"
                "raise SystemExit(subprocess.call([sys.executable, *sys.argv[6:]]))\n",
                encoding="utf-8",
            )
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
            brew.write_text('#!/bin/sh\n[ "$1" = list ] && echo "libomp 1.0"\n', encoding="utf-8")
            brew.chmod(0o755)
            rsync = bin_dir / "rsync"
            rsync.write_text('#!/bin/sh\ntouch "$RSYNC_MARKER"\n', encoding="utf-8")
            rsync.chmod(0o755)

            for symlink_component in (
                "Library",
                "Application Support",
                "app",
                "QuantLab",
                "Applications",
                "QuantLab.command",
                "QuantLab Stop.command",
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
                elif symlink_component == "Applications":
                    support.mkdir(parents=True)
                    (home / "Applications").symlink_to(target, target_is_directory=True)
                else:
                    support.mkdir(parents=True)
                    applications = home / "Applications"
                    applications.mkdir()
                    (applications / symlink_component).symlink_to(sentinel)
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
