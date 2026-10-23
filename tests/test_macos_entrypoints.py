import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class MacOSEntrypointTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
