import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install-macos.sh"
LAUNCHER = Path(__file__).resolve().parents[1] / "scripts" / "quantlab"
RELEASE_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_macos_release.sh"


def install_fixture(repo: Path) -> None:
    scripts = repo / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SCRIPT, scripts / SCRIPT.name)
    shutil.copy2(SCRIPT.parent / "install_macos_copy.py", scripts / "install_macos_copy.py")
    app = repo / "apps/api/app"
    app.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SCRIPT.parents[1] / "apps/api/app/instance_lock.py", app / "instance_lock.py")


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
    def test_failed_uv_sync_preserves_previous_app_and_cleans_stage(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            (source / "apps/api/app").mkdir(parents=True)
            (source / "apps/web/out").mkdir(parents=True)
            shutil.copy2(
                SCRIPT.parents[1] / "apps/api/app/instance_lock.py",
                source / "apps/api/app/instance_lock.py",
            )
            (source / "apps/web/out/index.html").write_text("new app")
            home = root / "home"
            app_dir = home / "Library/Application Support/QuantLab/app"
            app_dir.mkdir(parents=True)
            (app_dir / "keep.txt").write_text("previous app")
            bin_dir = root / "bin"
            bin_dir.mkdir()
            rsync = bin_dir / "rsync"
            rsync.write_text(
                f"#!{sys.executable}\n"
                "import shutil, sys\n"
                "shutil.copytree(sys.argv[-2], sys.argv[-1], dirs_exist_ok=True)\n",
                encoding="utf-8",
            )
            rsync.chmod(0o755)
            uv = bin_dir / "uv"
            uv.write_text(
                f"#!{sys.executable}\n"
                "import os, pathlib, sys\n"
                "if sys.argv[1] == 'sync':\n"
                "    pathlib.Path(os.environ['UV_ENV_CAPTURE']).write_text("
                "os.environ.get('UV_PROJECT_ENVIRONMENT', 'missing'))\n"
                "raise SystemExit(17)\n",
                encoding="utf-8",
            )
            uv.chmod(0o755)

            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT.parent / "install_macos_copy.py"),
                    str(source),
                    str(app_dir),
                    str(home / "Applications"),
                    str(uv),
                    "0",
                ],
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "HOME": str(home),
                    "PATH": f"{bin_dir}:{os.environ['PATH']}",
                    "UV_ENV_CAPTURE": str(root / "uv-environment"),
                    "UV_PROJECT_ENVIRONMENT": str(root / "external-venv"),
                },
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((root / "uv-environment").read_text(), "missing")
            self.assertEqual((app_dir / "keep.txt").read_text(), "previous app")
            self.assertFalse(list(app_dir.parent.glob(".app-install-*")))
            self.assertFalse(list(app_dir.parent.glob(".app-previous-*")))

    def test_launcher_install_failure_restores_previous_app(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            (source / "apps/api/app").mkdir(parents=True)
            (source / "apps/web/out").mkdir(parents=True)
            (source / "scripts").mkdir()
            shutil.copy2(
                SCRIPT.parents[1] / "apps/api/app/instance_lock.py",
                source / "apps/api/app/instance_lock.py",
            )
            (source / "apps/web/out/index.html").write_text("new app")
            (source / "scripts/validate_static_export.py").write_text("pass\n")
            (source / "scripts/QuantLab.command").write_text("start\n")
            (source / "scripts/QuantLab Stop.command").write_text("stop\n")
            home = root / "home"
            app_dir = home / "Library/Application Support/QuantLab/app"
            app_dir.mkdir(parents=True)
            (app_dir / "keep.txt").write_text("previous app")
            applications_dir = home / "Applications"
            applications_dir.mkdir()
            start_launcher = applications_dir / "QuantLab.command"
            stop_launcher = applications_dir / "QuantLab Stop.command"
            start_launcher.write_text("previous start\n")
            stop_launcher.write_text("previous stop\n")
            bin_dir = root / "bin"
            bin_dir.mkdir()
            rsync = bin_dir / "rsync"
            rsync.write_text(
                f"#!{sys.executable}\n"
                "import shutil, sys\n"
                "shutil.copytree(sys.argv[-2], sys.argv[-1], dirs_exist_ok=True)\n",
                encoding="utf-8",
            )
            rsync.chmod(0o755)
            uv = bin_dir / "uv"
            uv.write_text(
                f"#!{sys.executable}\n"
                "from pathlib import Path\n"
                "p = Path('.venv/bin/python')\n"
                "p.parent.mkdir(parents=True, exist_ok=True)\n"
                "p.write_text('#!/bin/sh\\nexit 0\\n')\n"
                "p.chmod(0o755)\n",
                encoding="utf-8",
            )
            uv.chmod(0o755)
            install = bin_dir / "install"
            install.write_text(
                "#!/bin/sh\n"
                'count=0; [ ! -f "$INSTALL_COUNT" ] || count=$(cat "$INSTALL_COUNT")\n'
                'count=$((count + 1)); echo "$count" > "$INSTALL_COUNT"\n'
                '[ "$count" -lt 2 ] || exit 17\n'
                'exec /usr/bin/install "$@"\n',
                encoding="utf-8",
            )
            install.chmod(0o755)

            command = [
                sys.executable,
                str(SCRIPT.parent / "install_macos_copy.py"),
                str(source),
                str(app_dir),
                str(applications_dir),
                str(uv),
                "0",
            ]
            environment = {
                **os.environ,
                "HOME": str(home),
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "INSTALL_COUNT": str(root / "install-count"),
            }
            result = subprocess.run(command, capture_output=True, text=True, env=environment)

            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((app_dir / "keep.txt").read_text(), "previous app")
            self.assertEqual(start_launcher.read_text(), "previous start\n")
            self.assertEqual(stop_launcher.read_text(), "previous stop\n")
            self.assertFalse(list(app_dir.parent.glob(".app-install-*")))
            self.assertFalse(list(app_dir.parent.glob(".app-previous-*")))

            shutil.rmtree(app_dir)
            start_launcher.unlink()
            stop_launcher.unlink()
            Path(environment["INSTALL_COUNT"]).unlink()
            result = subprocess.run(command, capture_output=True, text=True, env=environment)

            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(app_dir.exists())
            self.assertFalse(start_launcher.exists())
            self.assertFalse(stop_launcher.exists())
            self.assertEqual(list(applications_dir.iterdir()), [])
            self.assertFalse(list(app_dir.parent.glob(".app-install-*")))
            self.assertFalse(list(app_dir.parent.glob(".app-previous-*")))

    def test_release_python_discovery_includes_uv_sync_system_path_and_rejects_venvs(self):
        source = RELEASE_SCRIPT.read_text(encoding="utf-8")
        self.assertIn('SYSTEM_BIN_PATH="$(brew --prefix)/bin:/usr/local/bin:', source)
        self.assertIn("python find --no-project --system 3.12", source)
        self.assertIn('ln -s "$UV_PYTHON" "$TEST_TOOLS/python3.12"', source)
        self.assertIn('exec "$QUANTLAB_TEST_BREW" "$@"', source)
        self.assertNotIn('ln -s "$(command -v brew)"', source)
        self.assertIn('"$ROOT"/*|*/.venv/*|*/venv/*)', source)

    def test_release_service_starts_without_provider_or_github_credentials(self):
        source = RELEASE_SCRIPT.read_text(encoding="utf-8")
        safety_options_end = source.index("set -eu") + len("set -eu")
        sanitize_start = source.index("export QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS=1")
        self.assertEqual(source[safety_options_end:sanitize_start], "\n\n")
        unset_start = source.index("unset", sanitize_start)
        unset_end = source.index("\n\n", unset_start)
        unset_command = source[unset_start:unset_end].replace("\\\n", " ")
        for boundary in (
            "run_packaged_model_check() {",
            "cleanup() {",
            "run_packaged_model_check --mode prepare-data",
            '"$APP/scripts/quantlab" start',
        ):
            with self.subTest(boundary=boundary):
                self.assertLess(unset_end, source.index(boundary))
        for name in (
            "TIINGO_API_TOKEN",
            "TIINGO_RIGHTS_REVIEW_JSON",
            "ALPACA_PAPER_API_KEY",
            "ALPACA_PAPER_SECRET_KEY",
            "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON",
            "QUANTLAB_GITHUB_TOKEN",
            "GITHUB_TOKEN",
            "GH_TOKEN",
        ):
            with self.subTest(name=name):
                self.assertIn(name, unset_command.split())

    def test_release_acceptance_hides_extracted_package_before_launch(self):
        source = RELEASE_SCRIPT.read_text(encoding="utf-8")
        hide_package = source.index('mv "$TEST_ROOT/package" "$TEST_ROOT/package-unavailable"')
        installed_launch = source.index('"$APP/scripts/quantlab" start')
        self.assertLess(hide_package, installed_launch)
        self.assertIn('test ! -e "$SOURCE"', source[hide_package:installed_launch])

    def test_release_acceptance_checks_installed_dependencies_offline(self):
        source = RELEASE_SCRIPT.read_text(encoding="utf-8")
        install = source.index('sh "$SOURCE/scripts/install-macos.sh"')
        dependency_check = source.index(
            '"$SOURCE/tools/uv" --offline --no-cache pip check --python "$APP/.venv/bin/python"'
        )
        hide_package = source.index('mv "$TEST_ROOT/package" "$TEST_ROOT/package-unavailable"')
        self.assertLess(install, dependency_check)
        self.assertLess(dependency_check, hide_package)

    def test_release_acceptance_serves_the_supplied_static_export_homepage(self):
        source = RELEASE_SCRIPT.read_text(encoding="utf-8")
        self.assertIn(
            'if ! cmp -s "$STATIC_EXPORT/index.html" "$TEST_ROOT/index.html"; then',
            source,
        )

    def test_release_acceptance_checks_referenced_static_assets_after_homepage(self):
        source = RELEASE_SCRIPT.read_text(encoding="utf-8")
        homepage = source.index(
            'if ! cmp -s "$STATIC_EXPORT/index.html" "$TEST_ROOT/index.html"; then'
        )
        asset_check = source.index(
            '"$UV_PYTHON" "$ROOT/scripts/verify_macos_static_assets.py" '
        )
        self.assertLess(homepage, asset_check)
        self.assertNotIn('python3 "$ROOT/scripts/verify_macos_static_assets.py" ', source)

    def test_release_acceptance_uses_a_validated_isolated_test_port(self):
        source = RELEASE_SCRIPT.read_text(encoding="utf-8")
        self.assertIn('QUANTLAB_TEST_PORT=${QUANTLAB_TEST_PORT:-8765}', source)
        self.assertIn('lsof -nP -iTCP:"$QUANTLAB_TEST_PORT" -sTCP:LISTEN', source)
        self.assertIn('BASE_URL="http://127.0.0.1:$QUANTLAB_TEST_PORT"', source)
        self.assertIn("QUANTLAB_DEV_FRONTEND_ORIGIN=$BASE_URL", source)
        self.assertNotIn("http://127.0.0.1:8765", source)

    def test_release_acceptance_restores_api_state_into_a_fresh_data_root(self):
        source = RELEASE_SCRIPT.read_text(encoding="utf-8")
        create_record = source.index('"$BASE_URL/api/strategies" > "$TEST_ROOT/created.json"')
        backup = source.index('"$APP/scripts/quantlab" backup "$BACKUP_ARCHIVE"')
        restore = source.index('"$APP/scripts/quantlab" restore "$BACKUP_ARCHIVE" "$RESTORED_DATA"')
        restored_start = source.index(
            'QUANTLAB_DATA_DIR="$RESTORED_DATA" "$APP/scripts/quantlab" start'
        )
        restored_api_check = source.index(
            '"$BASE_URL/api/strategies" > "$TEST_ROOT/restored-strategies.json"'
        )

        self.assertLess(create_record, backup)
        self.assertLess(backup, restore)
        self.assertLess(restore, restored_start)
        self.assertLess(restored_start, restored_api_check)
        self.assertIn('BACKUP_ARCHIVE="$TEST_ROOT/QuantLab-backup.zip"', source)
        self.assertIn('RESTORED_DATA="$TEST_ROOT/restored-data"', source)
        self.assertIn('test -f "$RESTORED_DATA/quantlab.db"', source)
        self.assertIn('test -f "$QUANTLAB_DATA_DIR/quantlab.db"', source)
        self.assertIn('"SQLite data did not survive backup and restore"', source)

    def test_release_cleanup_fails_when_a_live_service_remains_after_success(self):
        source = RELEASE_SCRIPT.read_text(encoding="utf-8")
        start = source.index("cleanup() {")
        end = source.index("\n}", start) + 2
        cleanup = source[start:end]

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            test_root = root / "release-test"
            app = root / "app"
            launcher = app / "scripts/quantlab"
            launcher.parent.mkdir(parents=True)
            stop_log = root / "stops.log"
            launcher.write_text(
                '#!/bin/sh\nprintf "%s\\n" "$QUANTLAB_DATA_DIR" >> "$STOP_LOG"\n',
                encoding="utf-8",
            )
            launcher.chmod(0o755)
            (test_root / "data").mkdir(parents=True)
            (test_root / "restored-data/config").mkdir(parents=True)
            script = root / "run-cleanup.sh"
            script.write_text(
                'TEST_ROOT="$RELEASE_TEST_ROOT"\n'
                'RESTORED_DATA="$TEST_ROOT/restored-data"\n'
                'APP="$RELEASE_APP"\n'
                'KEEP_TEST_ROOT=0\n'
                f'STOP_LOG="{stop_log}"\n'
                'export STOP_LOG\n'
                'printf "%s\\n" "$$" > "$RESTORED_DATA/config/service.pid"\n'
                f"{cleanup}\n"
                "trap cleanup EXIT\ntrue\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                ["/bin/sh", script],
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "RELEASE_TEST_ROOT": str(test_root),
                    "RELEASE_APP": str(app),
                },
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(
                stop_log.read_text(encoding="utf-8").splitlines(),
                [str(test_root / "data"), str(test_root / "restored-data")],
            )
            self.assertTrue(test_root.is_dir())
            self.assertIn("preserving isolated files", result.stderr)

    def test_release_model_acceptance_prepares_imports_and_rechecks_after_restart(self):
        source = RELEASE_SCRIPT.read_text(encoding="utf-8")
        prepare = source.index("--mode prepare-data --data-dir")
        first_start = source.index('"$APP/scripts/quantlab" start')
        import_model = source.index("--mode import")
        training_result = source.index('--training-result "$QUANTLAB_TRAINING_RESULT"')
        dataset_manifest = source.index('--dataset-manifest "$QUANTLAB_DATASET_MANIFEST"')
        stop = source.index('"$APP/scripts/quantlab" stop', first_start)
        restart = source.index("--mode restart")

        self.assertLess(prepare, first_start)
        self.assertLess(first_start, import_model)
        self.assertLess(import_model, training_result)
        self.assertLess(import_model, dataset_manifest)
        self.assertLess(import_model, stop)
        self.assertLess(stop, restart)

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
        environment.pop("QUANTLAB_MODEL_BUNDLE", None)
        environment["QUANTLAB_REQUIRE_STATIC_EXPORT"] = "1"
        result = subprocess.run(
            ["/bin/sh", RELEASE_SCRIPT], capture_output=True, text=True, env=environment
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Set QUANTLAB_STATIC_EXPORT to the current Colab build", result.stderr)

    def test_production_acceptance_requires_a_synthetic_model(self):
        environment = os.environ.copy()
        environment["QUANTLAB_REQUIRE_STATIC_EXPORT"] = "1"
        environment["QUANTLAB_STATIC_EXPORT"] = "/tmp/quantlab-static-export"
        environment.pop("QUANTLAB_MODEL_BUNDLE", None)
        result = subprocess.run(
            ["/bin/sh", RELEASE_SCRIPT], capture_output=True, text=True, env=environment
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "Set QUANTLAB_MODEL_BUNDLE to a synthetic model bundle before production acceptance.",
            result.stderr,
        )

    def test_production_acceptance_requires_matching_training_artifacts(self):
        environment = os.environ.copy()
        environment.update(
            {
                "QUANTLAB_REQUIRE_STATIC_EXPORT": "1",
                "QUANTLAB_STATIC_EXPORT": "/tmp/quantlab-static-export",
                "QUANTLAB_MODEL_BUNDLE": "/tmp/model.qmodel",
                "QUANTLAB_DATASET_MANIFEST": "/tmp/dataset-manifest.json",
            }
        )
        environment.pop("QUANTLAB_TRAINING_RESULT", None)
        result = subprocess.run(
            ["/bin/sh", RELEASE_SCRIPT], capture_output=True, text=True, env=environment
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "Set QUANTLAB_TRAINING_RESULT to the matching synthetic training result",
            result.stderr,
        )

        environment["QUANTLAB_TRAINING_RESULT"] = "/tmp/training-result.json"
        environment.pop("QUANTLAB_DATASET_MANIFEST", None)
        result = subprocess.run(
            ["/bin/sh", RELEASE_SCRIPT], capture_output=True, text=True, env=environment
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "Set QUANTLAB_DATASET_MANIFEST to the matching synthetic dataset manifest",
            result.stderr,
        )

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
            install_fixture(repo)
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
                "if sys.argv[1:] == ['--version']:\n"
                " print('uv 0.11.14')\n"
                " raise SystemExit(0)\n"
                "assert sys.argv[1:5] == ['run', '--no-project', '--python', '3.12']\n"
                "assert sys.argv[5] == 'python'\n"
                "raise SystemExit(subprocess.call([sys.executable, *sys.argv[6:]]))\n",
                encoding="utf-8",
            )
            uv.chmod(0o755)
            script = repo / "scripts/install-macos.sh"
            install_fixture(repo)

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

    def test_copy_waits_for_service_start_then_refuses_running_custom_data_dir(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            data_dir = root / "user-data"
            config_dir = data_dir / "config"
            config_dir.mkdir(parents=True)
            (config_dir / "service.pid").write_text(f"{os.getpid()}\n", encoding="ascii")
            home = root / "home"
            app_dir = home / "Library/Application Support/QuantLab/app"
            marker = root / "rsync-called"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            rsync = bin_dir / "rsync"
            rsync.write_text('#!/bin/sh\ntouch "$RSYNC_MARKER"\n', encoding="utf-8")
            rsync.chmod(0o755)

            operation_lock = config_dir / "service-operation.lock"
            instance_lock = config_dir / "instance.lock"
            with operation_lock.open("a+") as operation, instance_lock.open("a+") as instance:
                fcntl.flock(operation.fileno(), fcntl.LOCK_EX)
                fcntl.flock(instance.fileno(), fcntl.LOCK_EX)
                process = subprocess.Popen(
                    [
                        sys.executable,
                        str(SCRIPT.parent / "install_macos_copy.py"),
                        str(SCRIPT.parent.parent),
                        str(app_dir),
                        str(home / "Applications"),
                        "/bin/true",
                        "0",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env={
                        **os.environ,
                        "PATH": f"{bin_dir}:{os.environ['PATH']}",
                        "HOME": str(home),
                        "QUANTLAB_DATA_DIR": str(data_dir),
                        "RSYNC_MARKER": str(marker),
                    },
                )
                fcntl.flock(instance.fileno(), fcntl.LOCK_UN)
                fcntl.flock(operation.fileno(), fcntl.LOCK_UN)
            stdout, stderr = process.communicate(timeout=20)
            self.assertNotEqual(process.returncode, 0, stdout + stderr)
            self.assertIn("service PID", stderr)
            self.assertFalse(marker.exists())
            self.assertTrue(operation_lock.is_file())

    def test_copy_fails_closed_for_relative_custom_data_dir(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "rsync-called"
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT.parent / "install_macos_copy.py"),
                    str(SCRIPT.parent.parent),
                    str(root / "app"),
                    str(root / "Applications"),
                    "/bin/true",
                    "0",
                ],
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "QUANTLAB_DATA_DIR": "relative-data",
                    "RSYNC_MARKER": str(marker),
                },
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("must be an absolute path", result.stderr)
            self.assertFalse(marker.exists())

    def test_copy_refuses_data_dir_inside_app_even_through_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source"
            app = source / "apps/api/app"
            app.mkdir(parents=True)
            shutil.copy2(
                SCRIPT.parents[1] / "apps/api/app/instance_lock.py",
                app / "instance_lock.py",
            )
            home = root / "home"
            app_dir = home / "Library/Application Support/QuantLab/app"
            data_dir = app_dir / "user-data"
            data_dir.mkdir(parents=True)
            (app_dir / "keep.txt").write_text("installed app", encoding="utf-8")
            (data_dir / "quantlab.db").write_text("user data", encoding="utf-8")
            alias = root / "data-alias"
            alias.symlink_to(data_dir, target_is_directory=True)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            rsync_marker = root / "rsync-called"
            rsync = bin_dir / "rsync"
            rsync.write_text(
                f"#!{sys.executable}\n"
                "from pathlib import Path\n"
                "Path(__import__('os').environ['RSYNC_MARKER']).touch()\n",
                encoding="utf-8",
            )
            rsync.chmod(0o755)

            for data_path in (data_dir, alias):
                with self.subTest(data_path=data_path):
                    result = subprocess.run(
                        [
                            sys.executable,
                            str(SCRIPT.parent / "install_macos_copy.py"),
                            str(source),
                            str(app_dir),
                            str(home / "Applications"),
                            "/bin/false",
                            "0",
                        ],
                        capture_output=True,
                        text=True,
                        env={
                            **os.environ,
                            "HOME": str(home),
                            "PATH": f"{bin_dir}:{os.environ['PATH']}",
                            "QUANTLAB_DATA_DIR": str(data_path),
                            "RSYNC_MARKER": str(rsync_marker),
                        },
                    )

                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("must be outside the installed app directory", result.stderr)
                    self.assertFalse(rsync_marker.exists())
                    self.assertFalse((data_dir / "config").exists())
                    self.assertEqual((app_dir / "keep.txt").read_text(), "installed app")
                    self.assertEqual((data_dir / "quantlab.db").read_text(), "user data")

    def test_copy_rejects_external_symlinked_data_parent_before_mkdir_or_rsync(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            home = root / "home"
            home.mkdir()
            target = root / "outside"
            target.mkdir()
            linked_parent = root / "external-link"
            linked_parent.symlink_to(target, target_is_directory=True)
            data_dir = linked_parent / "new-data"
            marker = root / "rsync-called"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            rsync = bin_dir / "rsync"
            rsync.write_text('#!/bin/sh\ntouch "$RSYNC_MARKER"\n', encoding="utf-8")
            rsync.chmod(0o755)

            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT.parent / "install_macos_copy.py"),
                    str(SCRIPT.parent.parent),
                    str(home / "Library/Application Support/QuantLab/app"),
                    str(home / "Applications"),
                    "/bin/true",
                    "0",
                ],
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "PATH": f"{bin_dir}:{os.environ['PATH']}",
                    "HOME": str(home),
                    "QUANTLAB_DATA_DIR": str(data_dir),
                    "RSYNC_MARKER": str(marker),
                },
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("refusing symlinked data directory", result.stderr)
            self.assertFalse((target / "new-data").exists())
            self.assertFalse(marker.exists())

    def test_copy_holds_operation_lock_through_complete_install(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source"
            home = root / "home"
            data_dir = root / "custom-data"
            config_dir = data_dir / "config"
            config_dir.mkdir(parents=True)
            app_dir = home / "Library/Application Support/QuantLab/app"
            applications_dir = home / "Applications"
            (source / "scripts").mkdir(parents=True)
            (source / "apps/api/app").mkdir(parents=True)
            (source / "apps/web/out").mkdir(parents=True)
            shutil.copy2(
                SCRIPT.parents[1] / "apps/api/app/instance_lock.py",
                source / "apps/api/app/instance_lock.py",
            )
            (source / "apps/web/out/index.html").write_text("<html></html>")
            (source / "scripts/validate_static_export.py").write_text("pass\n")
            (source / "scripts/QuantLab.command").write_text("start\n")
            (source / "scripts/QuantLab Stop.command").write_text("stop\n")
            rsync_started = root / "rsync-started"
            sync_started = root / "sync-started"
            validation_started = root / "validation-started"
            install_log = root / "install-log"
            install_started = root / "install-started"
            release = root / "rsync-release"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            rsync = bin_dir / "rsync"
            rsync.write_text(
                f"#!{sys.executable}\n"
                "import shutil, sys\n"
                "from pathlib import Path\n"
                "shutil.copytree(Path(sys.argv[-2]), Path(sys.argv[-1]), dirs_exist_ok=True)\n"
                "Path(__import__('os').environ['RSYNC_STARTED']).touch()\n",
                encoding="utf-8",
            )
            rsync.chmod(0o755)
            uv = bin_dir / "uv"
            uv.write_text(
                f"#!{sys.executable}\n"
                "import os, sys\n"
                "from pathlib import Path\n"
                "if sys.argv[1] == 'sync':\n"
                " Path(os.environ['SYNC_STARTED']).touch()\n"
                " target = Path('.venv/bin/python')\n"
                " target.parent.mkdir(parents=True, exist_ok=True)\n"
                " target.write_text('#!/bin/sh\\ntouch \\\"$VALIDATION_STARTED\\\"\\n')\n"
                " target.chmod(0o755)\n",
                encoding="utf-8",
            )
            uv.chmod(0o755)
            install = bin_dir / "install"
            install.write_text(
                '#!/bin/sh\nprintf "%s\\n" "$*" >> "$INSTALL_LOG"\n'
                'if [ "$(wc -l < "$INSTALL_LOG")" -eq 2 ]; then\n'
                '  touch "$INSTALL_STARTED"\n'
                '  while [ ! -e "$INSTALL_RELEASE" ]; do sleep 0.01; done\n'
                'fi\nexec /usr/bin/install "$@"\n',
                encoding="utf-8",
            )
            install.chmod(0o755)
            process = subprocess.Popen(
                [
                    sys.executable,
                    str(SCRIPT.parent / "install_macos_copy.py"),
                    str(source),
                    str(app_dir),
                    str(applications_dir),
                    str(uv),
                    "0",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env={
                    **os.environ,
                    "HOME": str(home),
                    "PATH": f"{bin_dir}:{os.environ['PATH']}",
                    "QUANTLAB_DATA_DIR": str(data_dir),
                    "RSYNC_STARTED": str(rsync_started),
                    "SYNC_STARTED": str(sync_started),
                    "VALIDATION_STARTED": str(validation_started),
                    "INSTALL_LOG": str(install_log),
                    "INSTALL_STARTED": str(install_started),
                    "INSTALL_RELEASE": str(release),
                },
            )
            deadline = time.monotonic() + 10
            while (
                not install_started.exists()
                and process.poll() is None
                and time.monotonic() < deadline
            ):
                time.sleep(0.01)
            started = install_started.exists()
            try:
                self.assertTrue(started)
                self.assertTrue(rsync_started.exists())
                self.assertTrue(sync_started.exists())
                self.assertTrue(validation_started.exists())
                operation_lock = config_dir / "service-operation.lock"
                with operation_lock.open("a+") as handle:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                release.touch()
            stdout, stderr = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 0, stdout + stderr)
            self.assertTrue((applications_dir / "QuantLab.command").is_file())
            self.assertTrue((applications_dir / "QuantLab Stop.command").is_file())

    def test_copy_refuses_instance_lock_without_pid_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / "home"
            data_dir = root / "custom-data"
            config_dir = data_dir / "config"
            config_dir.mkdir(parents=True)
            instance_lock = config_dir / "instance.lock"
            with instance_lock.open("a+") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                result = subprocess.run(
                    [
                        sys.executable,
                        str(SCRIPT.parent / "install_macos_copy.py"),
                        str(SCRIPT.parent.parent),
                        str(home / "Library/Application Support/QuantLab/app"),
                        str(home / "Applications"),
                        "/bin/true",
                        "0",
                    ],
                    capture_output=True,
                    text=True,
                    env={
                        **os.environ,
                        "HOME": str(home),
                        "QUANTLAB_DATA_DIR": str(data_dir),
                    },
                    timeout=10,
                )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("service is running", result.stderr)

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
                "if sys.argv[1:] == ['--version']:\n"
                " print('uv 0.11.14')\n"
                " raise SystemExit(0)\n"
                "raise SystemExit(subprocess.call([sys.executable, *sys.argv[6:]]))\n",
                encoding="utf-8",
            )
            uv.chmod(0o755)
            script = repo / "scripts/install-macos.sh"
            install_fixture(repo)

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
                    "QUANTLAB_DATA_DIR": str(home / "Library/Application Support/QuantLab"),
                },
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("service PID", result.stderr)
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

    def test_release_installer_requires_valid_bundled_uv_without_system_fallback(self):
        for variant in (
            "missing",
            "symlink",
            "non-executable",
            "wrong-version",
            "version-metadata",
        ):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                repo = root / "repo"
                (repo / "apps/web/out").mkdir(parents=True)
                (repo / "apps/web/out/index.html").write_text("fixture", encoding="utf-8")
                write_release_manifest(repo)
                install_fixture(repo)
                tools = repo / "tools"
                tools.mkdir()
                uv = tools / "uv"
                if variant == "symlink":
                    external_uv = root / "external-uv"
                    external_uv.write_text("#!/bin/sh\necho 'uv 0.11.14'\n", encoding="utf-8")
                    external_uv.chmod(0o755)
                    uv.symlink_to(external_uv)
                elif variant != "missing":
                    if variant == "version-metadata":
                        uv.write_text(
                            "#!/bin/sh\n"
                            'if [ "$1" = --version ]; then\n'
                            "  echo 'uv 0.11.14 (aarch64-apple-darwin)'\n"
                            'else\n  touch "$BUNDLED_UV_RUN"\n  exit 23\nfi\n',
                            encoding="utf-8",
                        )
                    else:
                        version = "0.11.13" if variant == "wrong-version" else "0.11.14"
                        uv.write_text(f"#!/bin/sh\necho 'uv {version}'\n", encoding="utf-8")
                    uv.chmod(0o644 if variant == "non-executable" else 0o755)

                bin_dir = root / "bin"
                bin_dir.mkdir()
                system_uv_marker = root / "system-uv-called"
                for name, body in {
                    "uname": '#!/bin/sh\ncase "$1" in -s) echo Darwin;; -m) echo arm64;; esac\n',
                    "brew": '#!/bin/sh\n[ "$1" = list ] && echo "libomp 1.0"\n',
                    "uv": f"#!/bin/sh\ntouch '{system_uv_marker}'\nexit 0\n",
                    "rsync": "#!/bin/sh\nexit 0\n",
                }.items():
                    tool = bin_dir / name
                    tool.write_text(body, encoding="utf-8")
                    tool.chmod(0o755)

                result = subprocess.run(
                    ["/bin/sh", repo / "scripts/install-macos.sh"],
                    capture_output=True,
                    text=True,
                    env={
                        **os.environ,
                        "HOME": str(root / "home"),
                        "PATH": f"{bin_dir}:/usr/bin:/bin",
                        "BUNDLED_UV_RUN": str(root / "bundled-uv-run"),
                    },
                )

                self.assertFalse(system_uv_marker.exists())
                if variant == "version-metadata":
                    self.assertEqual(result.returncode, 23, result.stderr)
                    self.assertTrue((root / "bundled-uv-run").exists())
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(
                        "requires bundled uv 0.11.14"
                        if variant == "wrong-version"
                        else "missing its executable bundled tools/uv",
                        result.stderr,
                    )

    def test_checkout_installer_keeps_system_uv_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            export = repo / "apps/web/out"
            export.mkdir(parents=True)
            (export / "index.html").write_text("fixture", encoding="utf-8")
            (export / "quantlab-source-revision.txt").write_text("a" * 40 + "\n")
            (repo / ".git").mkdir()
            install_fixture(repo)

            bin_dir = root / "bin"
            bin_dir.mkdir()
            uv_calls = root / "uv-calls"
            for name, body in {
                "uname": '#!/bin/sh\ncase "$1" in -s) echo Darwin;; -m) echo arm64;; esac\n',
                "brew": '#!/bin/sh\n[ "$1" = list ] && echo "libomp 1.0"\n',
                "git": "#!/bin/sh\necho " + "a" * 40 + "\n",
                "uv": f"#!/bin/sh\nprintf '%s\\n' \"$*\" > '{uv_calls}'\nexit 17\n",
                "rsync": "#!/bin/sh\nexit 0\n",
            }.items():
                tool = bin_dir / name
                tool.write_text(body, encoding="utf-8")
                tool.chmod(0o755)

            result = subprocess.run(
                ["/bin/sh", repo / "scripts/install-macos.sh"],
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "HOME": str(root / "home"),
                    "PATH": f"{bin_dir}:/usr/bin:/bin",
                },
            )

            self.assertEqual(result.returncode, 17, result.stderr)
            self.assertTrue(uv_calls.read_text().startswith("run --no-project --python 3.12"))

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
                "if sys.argv[1:] == ['--version']:\n"
                " print('uv 0.11.14')\n"
                " raise SystemExit(0)\n"
                "raise SystemExit(subprocess.call([sys.executable, *sys.argv[6:]]))\n",
                encoding="utf-8",
            )
            uv.chmod(0o755)
            script = repo / "scripts/install-macos.sh"
            install_fixture(repo)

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

    def test_release_manifest_rejects_export_changed_during_rsync(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            export = repo / "apps/web/out"
            export.mkdir(parents=True)
            (export / "index.html").write_text("<html>packaged</html>", encoding="utf-8")
            (repo / "scripts").mkdir()
            write_release_manifest(repo)
            for name in ("validate_static_export.py", "validate_macos_release_manifest.py"):
                source = SCRIPT.parents[0] / name
                (repo / "scripts" / name).write_text(
                    source.read_text(encoding="utf-8"), encoding="utf-8"
                )
            install_fixture(repo)
            (repo / "scripts/QuantLab.command").write_text("start\n", encoding="utf-8")
            (repo / "scripts/QuantLab Stop.command").write_text("stop\n", encoding="utf-8")

            bin_dir = root / "bin"
            bin_dir.mkdir()
            uv = bin_dir / "uv"
            uv.write_text(
                f"#!{sys.executable}\n"
                "import os, subprocess, sys\n"
                "from pathlib import Path\n"
                "if sys.argv[1:] == ['--version']:\n"
                " print('uv 0.11.14')\n"
                " raise SystemExit(0)\n"
                "if sys.argv[1] == 'run':\n"
                " raise SystemExit(subprocess.call([sys.executable, *sys.argv[6:]]))\n"
                "python = Path('.venv/bin/python')\n"
                "python.parent.mkdir(parents=True, exist_ok=True)\n"
                f"python.write_text('#!/bin/sh\\nexec {sys.executable} \"$@\"\\n')\n"
                "python.chmod(0o755)\n",
                encoding="utf-8",
            )
            uv.chmod(0o755)
            rsync = bin_dir / "rsync"
            rsync.write_text(
                f"#!{sys.executable}\n"
                "import os, shutil, sys\n"
                "from pathlib import Path\n"
                "source, destination = map(Path, sys.argv[-2:])\n"
                "if os.environ.get('REMOVE_MANIFEST'):\n"
                " (source / 'release-manifest.json').unlink()\n"
                "else:\n"
                " (source / 'apps/web/out/index.html').write_text("
                "'<html>changed but valid</html>')\n"
                "shutil.copytree(source, destination, dirs_exist_ok=True)\n",
                encoding="utf-8",
            )
            rsync.chmod(0o755)
            for name, body in {
                "uname": '#!/bin/sh\ncase "$1" in -s) echo Darwin;; -m) echo arm64;; esac\n',
                "brew": '#!/bin/sh\n[ "$1" = list ] && echo "libomp 1.0"\n',
            }.items():
                tool = bin_dir / name
                tool.write_text(body, encoding="utf-8")
                tool.chmod(0o755)
            (repo / "tools").mkdir()
            shutil.copy2(uv, repo / "tools/uv")

            home = root / "home"
            app = home / "Library/Application Support/QuantLab/app"
            app.mkdir(parents=True)
            sentinel = app / "keep.txt"
            sentinel.write_text("existing install", encoding="utf-8")
            result = subprocess.run(
                ["/bin/sh", repo / "scripts/install-macos.sh"],
                capture_output=True,
                text=True,
                env={**os.environ, "HOME": str(home), "PATH": f"{bin_dir}:/usr/bin:/bin"},
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("static export SHA-256 does not match release manifest", result.stderr)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "existing install")
            self.assertEqual(list(app.parent.glob(".app-install-*")), [])
            self.assertEqual(list(app.parent.glob(".app-previous-*")), [])

            (export / "index.html").write_text("<html>packaged</html>", encoding="utf-8")
            write_release_manifest(repo)
            result = subprocess.run(
                ["/bin/sh", repo / "scripts/install-macos.sh"],
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "HOME": str(home),
                    "PATH": f"{bin_dir}:/usr/bin:/bin",
                    "REMOVE_MANIFEST": "1",
                },
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("release manifest is missing or unreadable", result.stderr)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "existing install")
            self.assertEqual(list(app.parent.glob(".app-install-*")), [])
            self.assertEqual(list(app.parent.glob(".app-previous-*")), [])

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
                "if sys.argv[1:] == ['--version']:\n"
                " print('uv 0.11.14')\n"
                " raise SystemExit(0)\n"
                "raise SystemExit(subprocess.call([sys.executable, *sys.argv[6:]]))\n",
                encoding="utf-8",
            )
            uv.chmod(0o755)
            script = repo / "scripts/install-macos.sh"
            install_fixture(repo)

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
