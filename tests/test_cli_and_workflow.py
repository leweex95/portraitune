import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from portraitune.cli import main
from portraitune.contracts.v1 import CapabilityStatus


ROOT = Path(__file__).resolve().parents[1]


class CliAndWorkflowTests(unittest.TestCase):
    def test_provider_inspection_discloses_evidence_status(self):
        with tempfile.TemporaryDirectory() as temp:
            output = io.StringIO()
            env = {"LOCALAPPDATA": temp, "PORTRAITUNE_ALLOW_PAID_INFERENCE": "0"}
            with patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(output):
                status = main(["providers"])
        self.assertEqual(status, 0)
        self.assertIn("documented", output.getvalue())
        self.assertIn("fixture-verified", output.getvalue())
        self.assertIn("unsupported", output.getvalue())
        self.assertIn("unverified", output.getvalue())
        self.assertIn("live-verified", {item.value for item in CapabilityStatus})

    def test_configuration_validation_never_prints_credentials(self):
        with tempfile.TemporaryDirectory() as temp:
            output = io.StringIO()
            env = {
                "PORTRAITUNE_DATA_DIR": str(Path(temp) / "private"),
                "PORTRAITUNE_ALLOW_PAID_INFERENCE": "0",
                "OPENAI_API_KEY": "never-print-this",
            }
            with patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(output):
                status = main(["config", "validate"])
            self.assertEqual(status, 0)
            self.assertIn("Paid inference: disabled", output.getvalue())
            self.assertNotIn("never-print-this", output.getvalue())

    def test_scheduled_workflow_is_gated_private_and_non_overlapping(self):
        workflow = (ROOT / ".github" / "workflows" / "scheduled-execution.yml").read_text()
        self.assertIn('cron: "0 2 * * *"', workflow)
        self.assertIn("runs-on: [self-hosted, Windows]", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("PORTRAITUNE_SCHEDULED_EXECUTION_ENABLED", workflow)
        self.assertIn("PORTRAITUNE_ALLOW_PAID_INFERENCE", workflow)
        self.assertIn("uv run portraitune config validate", workflow)
        self.assertIn("uv sync --frozen --no-dev", workflow)
        self.assertNotIn("upload-artifact", workflow)

    def test_ci_runs_governance_lint_types_and_behavioral_tests(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
        self.assertIn("uv sync --frozen --all-groups", workflow)
        self.assertIn("uv run ruff check .", workflow)
        self.assertIn("uv run pyright", workflow)
        self.assertIn("uv run pytest -q", workflow)


if __name__ == "__main__":
    unittest.main()
