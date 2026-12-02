import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "colab_browser_smoke.py"
SPEC = importlib.util.spec_from_file_location("colab_browser_smoke_t068", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
SMOKE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SMOKE)


def make_packaged_service_cli(root: Path, source_revision: str) -> Path:
    app_root = root / "home" / "Library" / "Application Support" / "QuantLab" / "app"
    service_cli = app_root / "scripts" / "quantlab"
    service_cli.parent.mkdir(parents=True)
    service_cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    service_cli.chmod(0o755)
    static_dir = app_root / "apps" / "web" / "out"
    static_dir.mkdir(parents=True)
    (static_dir / "quantlab-source-revision.txt").write_text(
        source_revision + "\n", encoding="ascii"
    )
    (static_dir / "index.html").write_text("packaged app", encoding="utf-8")
    digest = hashlib.sha256()
    for path in sorted(static_dir.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(static_dir).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    manifest = {
        "format": "quantlab-macos-arm64-v1",
        "source_commit": source_revision,
        "static_export_sha256": digest.hexdigest(),
        "uv_version": "0.11.14",
    }
    (app_root / "release-manifest.json").write_text(
        json.dumps(manifest) + "\n", encoding="utf-8"
    )
    return service_cli


class T068PackagedBrowserTests(unittest.TestCase):
    def test_packaged_mode_refuses_to_reuse_a_nonempty_data_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary) / "data"
            data_dir.mkdir()
            (data_dir / "existing.sqlite").write_text("preserve", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "new or empty directory"):
                SMOKE.prepare_isolated_t068_data_dir(data_dir)
            self.assertEqual(
                (data_dir / "existing.sqlite").read_text(encoding="utf-8"), "preserve"
            )
            new_data_dir = Path(temporary) / "new-data"
            SMOKE.prepare_isolated_t068_data_dir(new_data_dir)
            self.assertTrue(new_data_dir.is_dir())

    def test_packaged_mode_requires_the_validated_isolated_service(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            revision = "a" * 40
            service_cli = make_packaged_service_cli(root, revision)
            args = [
                "--t068-packaged-portfolio-only",
                "--base-url",
                f"http://{SMOKE.HOST}:{SMOKE.PORT}",
                "--data-dir",
                str(root / "data"),
                "--service-cli",
                str(service_cli),
            ]
            parsed = SMOKE.parse_args(args, source_revision=revision)
            self.assertTrue(parsed.t068_packaged_portfolio_only)
            self.assertEqual(Path(parsed.service_cli), service_cli.resolve())
            with self.assertRaises(SystemExit):
                SMOKE.parse_args(args[:-2], source_revision=revision)

    def test_packaged_mode_runs_the_t068_ui_and_restart_contract(self):
        source = SCRIPT.read_text(encoding="utf-8")
        mode = source.split("def run_t068_packaged_portfolio(", 1)[1].split(
            "\ndef main()", 1
        )[0]
        for contract in (
            "targeted.seed_targeted_paper_data(data_dir)",
            "targeted.check_paper_account_feedback_scope(page)",
            "targeted.check_supervised_paper_lifecycle(page, base_url, log_path)",
            "restart_smoke_api(None, env=env, log_path=log_path, service_cli=service_cli)",
            "validate_external_service(base_url, data_dir, source_revision)",
            "targeted.check_persisted_paper_portfolio_snapshot(page, base_url, snapshot)",
            'row.get("status") == "active"',
            '"QUANTLAB_DATA_DIR": str(data_dir)',
        ):
            with self.subTest(contract=contract):
                self.assertIn(contract, mode)
        main = source.split("def main()", 1)[1]
        self.assertIn("if args.t068_packaged_portfolio_only:", main)
        self.assertIn("run_t068_packaged_portfolio(", main)


if __name__ == "__main__":
    unittest.main()
