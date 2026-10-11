import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install-macos.sh"


class MacOSInstallerTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
