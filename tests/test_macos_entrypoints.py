import os
import subprocess
import tempfile
import unittest
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class MacOSEntrypointTests(unittest.TestCase):
    def test_private_python_ignores_external_pythonhome(self):
        with tempfile.TemporaryDirectory(prefix="QuantLab private Python ") as directory:
            root = Path(directory)
            launcher = root / "scripts/quantlab"
            launcher.parent.mkdir()
            launcher.write_bytes((ROOT / "scripts/quantlab").read_bytes())
            launcher.chmod(0o755)
            environment = root / ".venv"
            venv.EnvBuilder(with_pip=False, symlinks=True).create(environment)
            service = root / "apps/api/app/service.py"
            service.parent.mkdir(parents=True)
            service.write_text(
                "import sys\nprint(sys.prefix)\nprint(sys.argv[1:])\n", encoding="utf-8"
            )

            result = subprocess.run(
                [str(launcher), "status"],
                cwd=root.parent,
                capture_output=True,
                text=True,
                env={**os.environ, "PYTHONHOME": str(root / "unrelated Python")},
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            prefix, *arguments = result.stdout.splitlines()
            self.assertEqual(Path(prefix).resolve(), environment.resolve())
            self.assertEqual(arguments, ["['status']"])

    def test_entrypoints_forward_arguments_and_exit_status_from_paths_with_spaces(self):
        wrappers = {
            "QuantLab.command": ("scripts/QuantLab.command", ["from root"], ["from root"]),
            "scripts/install-mac.sh": (
                "scripts/install-macos.sh",
                ["--flag", "with spaces"],
                ["--flag", "with spaces"],
            ),
            "scripts/start-mac.sh": (
                "installed/scripts/quantlab",
                ["with spaces"],
                ["start", "with spaces"],
            ),
            "scripts/stop-mac.sh": (
                "installed/scripts/quantlab",
                ["with spaces"],
                ["stop", "with spaces"],
            ),
        }
        with tempfile.TemporaryDirectory(prefix="QuantLab path with spaces ") as directory:
            fixture = Path(directory) / "source tree with spaces"
            scripts = fixture / "scripts"
            scripts.mkdir(parents=True)
            fixture_home = Path(directory) / "home with spaces"
            for name in {canonical for canonical, _, _ in wrappers.values()}:
                target = fixture / name
                if name.startswith("installed/"):
                    target = fixture_home / "Library/Application Support/QuantLab/app"
                    target /= "scripts/quantlab"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(
                    '#!/bin/sh\nprintf "<%s>\\n" "$@"\nexit 17\n', encoding="utf-8"
                )
                target.chmod(0o644 if name == "scripts/install-macos.sh" else 0o755)
            working_directory = Path(directory) / "working directory with spaces"
            working_directory.mkdir()

            for wrapper, (canonical, args, forwarded) in wrappers.items():
                with self.subTest(wrapper=wrapper):
                    executable = fixture / wrapper
                    executable.parent.mkdir(parents=True, exist_ok=True)
                    executable.write_bytes((ROOT / wrapper).read_bytes())
                    executable.chmod(0o755)
                    result = subprocess.run(
                        [str(executable), *args],
                        cwd=working_directory,
                        capture_output=True,
                        text=True,
                        env={"HOME": str(fixture_home), "PATH": "/usr/bin:/bin"},
                        check=False,
                    )

                    self.assertEqual(result.returncode, 17, result.stderr)
                    self.assertEqual(result.stdout.splitlines(), [f"<{arg}>" for arg in forwarded])

    def test_quantlab_launcher_opens_the_selected_test_port(self):
        with tempfile.TemporaryDirectory(prefix="QuantLab launcher port ") as directory:
            root = Path(directory)
            home = root / "home"
            scripts = home / "Library/Application Support/QuantLab/app/scripts"
            scripts.mkdir(parents=True)
            (scripts / "quantlab").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (scripts / "quantlab").chmod(0o755)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            open_stub = bin_dir / "open"
            open_stub.write_text(
                '#!/bin/sh\nprintf \'%s\\n\' "$@" > "$OPEN_CAPTURE"\n',
                encoding="utf-8",
            )
            open_stub.chmod(0o755)

            for port in (None, "19011"):
                with self.subTest(port=port):
                    capture = root / "opened-url"
                    environment = {
                        "HOME": str(home),
                        "PATH": str(bin_dir),
                        "OPEN_CAPTURE": str(capture),
                    }
                    if port is not None:
                        environment["QUANTLAB_TEST_PORT"] = port
                    result = subprocess.run(
                        ["/bin/sh", str(ROOT / "scripts/QuantLab.command")],
                        capture_output=True,
                        text=True,
                        env=environment,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(
                        capture.read_text(encoding="utf-8").strip(),
                        f"http://127.0.0.1:{port or 8765}",
                    )


if __name__ == "__main__":
    unittest.main()
