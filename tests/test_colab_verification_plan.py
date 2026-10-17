import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.colab_verification_plan import make_plan, tier_for_path


class VerificationPlanTests(unittest.TestCase):
    def test_documentation_only_change_runs_only_diff_check(self):
        plan = make_plan("a" * 40, "b" * 40, ["TASKS.md", "DECISIONS.md"])

        self.assertEqual(plan["tiers"], ["docs-only"])
        self.assertEqual(plan["checks"], ["Local: git diff --check"])
        self.assertEqual(plan["skipped_checks_status"], "pending")

    def test_frontend_and_backend_changes_union_their_tiers(self):
        paths = ["apps/web/app/portfolio-panel.tsx", "packages/quantlab_core/model.py"]
        plan = make_plan("a" * 40, "b" * 40, paths)

        self.assertEqual(plan["tiers"], ["frontend", "backend-core"])
        self.assertIn("Colab: pnpm web:typecheck", plan["checks"])
        self.assertIn("Colab: focused pytest files or node IDs", plan["checks"])
        self.assertIn(
            "Colab: focused API integration pytest node IDs or targeted browser flow",
            plan["checks"],
        )
        self.assertIn("full browser smoke", plan["release_gates"][2])

    def test_notebook_workflow_defaults_to_backend_core_tier(self):
        self.assertEqual(tier_for_path("colab/00_setup.ipynb"), "backend-core")
        self.assertEqual(tier_for_path("scripts/colab_verification_plan.py"), "backend-core")

    def test_requirements_file_is_not_misclassified_as_documentation(self):
        plan = make_plan("a" * 40, "b" * 40, ["requirements.txt", "requirements-dev.txt"])

        self.assertEqual(plan["tiers"], ["backend-core"])
        self.assertIn("Colab: focused pytest files or node IDs", plan["checks"])
