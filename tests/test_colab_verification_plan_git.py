import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.colab_verification_plan import changed_paths, make_plan


class ChangedPathsGitTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp_dir.name)
        self._git("init", "-q")
        self._git("config", "user.name", "QuantLab test")
        self._git("config", "user.email", "quantlab-test@example.invalid")
        self._write("base.txt", "base\n")
        self._git("add", "base.txt")
        self._git("commit", "-qm", "base")
        self.base_sha = self._git("rev-parse", "HEAD")
        self._git("switch", "-qc", "source")
        self._write("base.txt", "source\n")
        self._write("apps/api/main.py", "source\n")
        self._git("add", "base.txt", "apps/api/main.py")
        self._git("commit", "-qm", "source changes")
        self.source_sha = self._git("rev-parse", "HEAD")

    def tearDown(self):
        self.temp_dir.cleanup()

    def _git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def _write(self, relative_path, content):
        path = self.repo / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def test_full_ancestor_sha_pair_returns_changed_paths(self):
        self.assertEqual(len(self.base_sha), 40)
        self.assertEqual(len(self.source_sha), 40)
        self.assertEqual(
            changed_paths(self.repo, self.base_sha, self.source_sha),
            ["apps/api/main.py", "base.txt"],
        )

    def test_cross_tier_rename_keeps_both_paths_and_tiers(self):
        old = "apps/api/main.py"
        new = "retired API\tnotes.md"
        self._git("config", "diff.renames", "true")
        self._git("mv", old, new)
        self._git("commit", "-qm", "retire API example")
        tip = self._git("rev-parse", "HEAD")

        paths = changed_paths(self.repo, self.source_sha, tip)

        self.assertEqual(paths, [old, new])
        self.assertEqual(make_plan(self.source_sha, tip, paths)["tiers"], ["docs", "backend"])

    def test_copy_from_modified_file_lists_each_path_once(self):
        original = "apps/api/main.py"
        copy = "example.md"
        self._git("config", "diff.renames", "copies")
        (self.repo / copy).write_bytes((self.repo / original).read_bytes())
        self._write(original, "updated\n")
        self._git("add", original, copy)
        self._git("commit", "-qm", "copy API example")
        tip = self._git("rev-parse", "HEAD")

        self.assertEqual(changed_paths(self.repo, self.source_sha, tip), [original, copy])

    def test_abbreviated_sha_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "full 40- or 64-character Git SHA"):
            changed_paths(self.repo, self.base_sha[:7], self.source_sha)

    def test_unavailable_full_sha_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "base SHA is not available"):
            changed_paths(self.repo, "f" * 40, self.source_sha)

    def test_base_must_be_an_ancestor_of_source(self):
        self._git("switch", "-qc", "other", self.base_sha)
        self._write("other.txt", "other history\n")
        self._git("add", "other.txt")
        self._git("commit", "-qm", "divergent changes")
        other_sha = self._git("rev-parse", "HEAD")

        with self.assertRaisesRegex(ValueError, "base SHA must be an ancestor"):
            changed_paths(self.repo, self.source_sha, other_sha)


if __name__ == "__main__":
    unittest.main()
