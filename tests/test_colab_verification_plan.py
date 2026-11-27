import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.colab_verification_plan import make_plan, tier_for_path


class VerificationPlanTests(unittest.TestCase):
    RELEASE_GATES = [
        "serial full Python suite with pytest --durations=20",
        "Ruff",
        "full browser smoke",
        "deterministic synthetic historical backtest",
        "setup in a separate clean Colab runtime",
        "macOS ARM64 acceptance",
    ]

    def test_documentation_only_change_runs_only_diff_check(self):
        plan = make_plan("a" * 40, "b" * 40, ["TASKS.md", "DECISIONS.md"])

        self.assertEqual(plan["tiers"], ["docs-only"])
        self.assertEqual(
            plan["checks"],
            [f"Local: git diff --check {'a' * 40}...{'b' * 40}"],
        )
        self.assertEqual(plan["release_gates"], self.RELEASE_GATES)
        self.assertEqual(plan["skipped_checks_status"], "pending")

    def test_colab_evidence_only_change_runs_only_diff_check(self):
        plan = make_plan(
            "a" * 40,
            "b" * 40,
            [
                "TASKS.md",
                "artifacts/colab/verification/run.json",
                "artifacts/colab/verification/run.log",
                "artifacts/colab/verification/evidence.zip",
            ],
        )

        self.assertEqual(plan["tiers"], ["docs-only"])
        self.assertEqual(len(plan["checks"]), 1)
        self.assertTrue(plan["checks"][0].startswith("Local: git diff --check "))
        self.assertEqual(plan["skipped_checks_status"], "pending")

    def test_macos_and_ci_verification_evidence_only_change_runs_only_diff_check(self):
        plan = make_plan(
            "a" * 40,
            "b" * 40,
            [
                "artifacts/macos/verification/arm64.json",
                "artifacts/macos/verification/evidence.zip",
                "artifacts/macos/verification/run.log",
                "artifacts/ci/verification/jobs.txt",
                "artifacts/ci/verification/manifest.md",
            ],
        )

        self.assertEqual(plan["tiers"], ["docs-only"])
        self.assertEqual(len(plan["checks"]), 1)
        self.assertTrue(plan["checks"][0].startswith("Local: git diff --check "))

    def test_verification_evidence_keeps_code_tier_and_adds_diff_check(self):
        plan = make_plan(
            "a" * 40,
            "b" * 40,
            [
                "apps/api/app.py",
                "artifacts/macos/verification/result.json",
                "artifacts/ci/verification/evidence.zip",
            ],
        )

        self.assertEqual(plan["tiers"], ["docs", "backend"])
        self.assertIn("Local: git diff --check " + "a" * 40 + "..." + "b" * 40, plan["checks"])
        self.assertIn("Colab: focused backend pytest files or node IDs", plan["checks"])
        self.assertIn(
            "Colab: relevant integration test or browser flow for the changed boundary",
            plan["checks"],
        )

    def test_executable_and_unknown_verification_paths_keep_backend_tier(self):
        paths = [
            "artifacts/ci/verification/check.py",
            "artifacts/macos/verification/package.sh",
            "artifacts/ci/verification/unknown.data",
            "artifacts/other/verification/evidence.json",
            "artifacts/colab/export.py",
        ]
        plan = make_plan("a" * 40, "b" * 40, paths)

        self.assertEqual(plan["tiers"], ["backend"])
        self.assertEqual(
            plan["checks"],
            [
                "Colab: focused backend pytest files or node IDs",
                "Colab: relevant integration test or browser flow for the changed boundary",
            ],
        )

    def test_frontend_change_gets_frontend_checks(self):
        plan = make_plan("a" * 40, "b" * 40, ["apps/web/app/page.tsx"])

        self.assertEqual(plan["tiers"], ["frontend"])
        self.assertEqual(
            plan["checks"],
            [
                "Colab: applicable .mjs unit tests via Node 22.14 --experimental-strip-types",
                "Colab: pnpm web:typecheck",
                "Colab: pnpm web:build and scripts/validate_static_export.py",
                "Colab: targeted browser check for each changed section",
            ],
        )

    def test_backend_change_gets_backend_and_boundary_checks(self):
        plan = make_plan("a" * 40, "b" * 40, ["apps/api/app.py"])

        self.assertEqual(plan["tiers"], ["backend"])
        self.assertEqual(
            plan["checks"],
            [
                "Colab: focused backend pytest files or node IDs",
                "Colab: relevant integration test or browser flow for the changed boundary",
            ],
        )

    def test_quant_core_change_gets_core_and_boundary_checks(self):
        plan = make_plan("a" * 40, "b" * 40, ["packages/quantlab_core/model.py"])

        self.assertEqual(plan["tiers"], ["quant-core"])
        self.assertEqual(
            plan["checks"],
            [
                "Colab: focused quantlab_core pytest files or node IDs",
                "Colab: relevant integration test or browser flow for the changed boundary",
            ],
        )

    def test_mixed_changes_union_frontend_backend_and_quant_core_tiers(self):
        paths = [
            "apps/web/app/portfolio-panel.tsx",
            "apps/api/app.py",
            "packages/quantlab_core/model.py",
        ]
        plan = make_plan("a" * 40, "b" * 40, paths)

        self.assertEqual(plan["tiers"], ["frontend", "backend", "quant-core"])
        self.assertIn("Colab: pnpm web:typecheck", plan["checks"])
        self.assertIn("Colab: focused backend pytest files or node IDs", plan["checks"])
        self.assertIn("Colab: focused quantlab_core pytest files or node IDs", plan["checks"])
        self.assertIn(
            "Colab: relevant integration test or browser flow for the changed boundary",
            plan["checks"],
        )
        self.assertEqual(plan["release_gates"], self.RELEASE_GATES)

    def test_notebook_workflow_defaults_to_backend_tier(self):
        self.assertEqual(tier_for_path("colab/00_setup.ipynb"), "backend")
        self.assertEqual(tier_for_path("scripts/colab_verification_plan.py"), "backend")
        plan = make_plan("a" * 40, "b" * 40, ["colab/00_setup.ipynb"])

        self.assertIn(
            "Colab: focused workflow regressions, including tests/test_colab_notebook_setup.py for notebook changes and tests/test_colab_verification_plan.py plus tests/test_colab_verification_plan_git.py for plan changes",
            plan["checks"],
        )
        self.assertEqual(plan["skipped_checks_status"], "pending")

    def test_verification_plan_change_selects_both_plan_regression_suites(self):
        plan = make_plan(
            "a" * 40, "b" * 40, ["scripts/colab_verification_plan.py"]
        )

        self.assertIn(
            "Colab: focused workflow regressions, including tests/test_colab_notebook_setup.py for notebook changes and tests/test_colab_verification_plan.py plus tests/test_colab_verification_plan_git.py for plan changes",
            plan["checks"],
        )
        self.assertEqual(plan["skipped_checks_status"], "pending")

    def test_colab_documentation_only_change_skips_workflow_regressions(self):
        plan = make_plan("a" * 40, "b" * 40, ["colab/README.md"])

        self.assertEqual(plan["tiers"], ["docs-only"])
        self.assertEqual(len(plan["checks"]), 1)
        self.assertTrue(plan["checks"][0].startswith("Local: git diff --check "))

    def test_shared_quantitative_package_has_its_own_tier(self):
        self.assertEqual(tier_for_path("packages/quantlab_core/model.py"), "quant-core")
        self.assertEqual(
            tier_for_path("tests/test_quantlab_core_csv_market_data.py"), "quant-core"
        )

    def test_requirements_file_is_not_misclassified_as_documentation(self):
        plan = make_plan("a" * 40, "b" * 40, ["requirements.txt", "requirements-dev.txt"])

        self.assertEqual(plan["tiers"], ["backend"])
        self.assertIn("Colab: focused backend pytest files or node IDs", plan["checks"])
