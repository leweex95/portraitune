import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError

from portraitune.config import Settings
from portraitune.engine import (
    ExecutionEngine,
    ExecutionFailure,
    ExecutionRequest,
    PaidInferenceBlocked,
)
from portraitune.execution_store import ExecutionBusy
from portraitune.providers.base import ProviderResult
from portraitune.providers.http import ProviderError
from tests.helpers import image_bytes, photo_paths


class FakeProvider:
    name = "openai"

    def __init__(self, result=None, failure=None):
        self.calls = 0
        self.result = result or ProviderResult(
            provider="openai", requested_model="model", served_model="actual-model",
            text="analysis fixture", input_tokens=100, output_tokens=20,
            cost_usd=Decimal("0.01"), provider_request_id="request-fixture",
        )
        self.failure = failure

    def analyze(self, model, prompt, image, media_type):
        self.calls += 1
        if self.failure:
            raise self.failure
        return replace(self.result, requested_model=model)

    def edit(self, model, prompt, image, media_type):
        self.calls += 1
        if self.failure:
            raise self.failure
        return ProviderResult(
            provider="openai", requested_model=model, served_model=None,
            image=image_bytes(color=(12, 34, 56)),
        )


class ExecutionEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.private = Path(self.temp.name) / "private-data"
        self.settings = Settings(
            data_dir=self.private,
            allow_paid_inference=True,
            max_spend_usd=Decimal("2"),
            request_cost_reserve_usd=Decimal("0.10"),
            max_inferences=20,
            max_generations=20,
            max_concurrency=1,
            timeout_seconds=2,
            max_retries=1,
            openai_api_key="not-a-real-key",
        )
        self.engine = ExecutionEngine(self.settings)
        self.provider = FakeProvider()
        self.engine.provider_map["openai"] = self.provider
        self.artifacts = self.engine.artifacts.ingest(
            photo_paths(Path(self.temp.name), count=10, distinct=True)
        )

    def request(self, artifact_ids=None, **changes):
        values = {
            "operation": "analyze",
            "provider": "openai",
            "model": "requested-model",
            "artifact_ids": artifact_ids or [self.artifacts[0].artifact_id],
            "prompt": "Describe this private photograph.",
            "prompt_version": "analysis-v1",
            "max_inferences": 20,
            "max_generations": 20,
            "max_cost_usd": Decimal("2"),
            "request_cost_reserve_usd": Decimal("0.10"),
        }
        values.update(changes)
        return ExecutionRequest(**values)

    def test_cached_requests_reuse_valid_result(self):
        request = self.request()
        first_id, first_status = self.engine.execute(request)
        second_id, second_status = self.engine.execute(request)
        self.assertEqual((first_status, second_status), ("completed", "completed"))
        self.assertEqual(self.provider.calls, 1)
        self.assertFalse(self.engine.store.tasks(first_id)[0]["cache_hit"])
        self.assertTrue(self.engine.store.tasks(second_id)[0]["cache_hit"])
        provenance = self.engine.store.provenance(first_id)[0]
        self.assertEqual(provenance["requested_model"], "requested-model")
        self.assertEqual(provenance["served_model"], "actual-model")
        self.assertEqual(provenance["cost_status"], "measured")
        self.assertEqual(provenance["input_tokens"], 100)

    def test_independent_execution_bypasses_read_and_write_cache(self):
        request = self.request()
        self.engine.execute(request)
        independent = self.request(independent=True)
        self.engine.execute(independent)
        self.engine.execute(request)
        self.assertEqual(self.provider.calls, 2)

    def test_paid_inference_is_blocked_before_provider_call(self):
        self.engine.settings = self.settings.model_copy(update={"allow_paid_inference": False})
        self.engine.provider_map["openai"] = self.provider
        with self.assertRaises(PaidInferenceBlocked):
            self.engine.execute(self.request())
        self.assertEqual(self.provider.calls, 0)
        self.assertEqual(self.engine.store.list()[0]["status"], "failed")

    def test_resume_cannot_exceed_lowered_configured_budgets(self):
        request = self.request()
        execution_id = self.engine.store.create(
            request, [self.engine._cache_key(request, self.artifacts[0].sha256)]
        )
        self.engine.settings = self.settings.model_copy(
            update={"max_spend_usd": Decimal("1")}
        )
        with self.assertRaises(PaidInferenceBlocked):
            self.engine.resume(execution_id)
        self.assertEqual(self.provider.calls, 0)

    def test_generation_and_inference_budgets_are_enforced(self):
        request = self.request(
            artifact_ids=[item.artifact_id for item in self.artifacts[:2]],
            operation="edit", max_inferences=1, max_generations=1,
        )
        keys = [
            self.engine._cache_key(request, item.sha256)
            for item in self.artifacts[:2]
        ]
        execution_id = self.engine.store.create(request, keys)
        with self.assertRaises(ExecutionFailure):
            self.engine.resume(execution_id)
        self.assertEqual(self.provider.calls, 1)
        self.assertEqual(self.engine.store.get(execution_id)["status"], "interrupted")
        task_states = [row["state"] for row in self.engine.store.tasks(execution_id)]
        self.assertEqual(task_states, ["completed", "pending"])

    def test_interrupted_execution_resumes_pending_work_without_repeating_completed_task(self):
        request = self.request(
            artifact_ids=[item.artifact_id for item in self.artifacts[:2]]
        )
        keys = [
            self.engine._cache_key(request, item.sha256)
            for item in self.artifacts[:2]
        ]
        execution_id = self.engine.store.create(request, keys)
        first_task = self.engine.store.tasks(execution_id)[0]
        output = self.engine.artifacts.add(
            b"already complete", "analysis", "text/plain", ".txt"
        )
        with self.engine.database.connect() as connection:
            connection.execute(
                """UPDATE executions SET status='running', started_at=?, heartbeat_at=?
                   WHERE execution_id=?""",
                ("2000-01-01T00:00:00+00:00", "2000-01-01T00:00:00+00:00", execution_id),
            )
            connection.execute(
                """UPDATE execution_tasks SET state='completed', billable=1,
                   output_artifact_id=?, finished_at=? WHERE task_id=?""",
                (output.artifact_id, "2000-01-01T00:00:00+00:00", first_task["task_id"]),
            )
        status = self.engine.resume(execution_id)
        self.assertEqual(status, "completed")
        self.assertEqual(self.provider.calls, 1)
        self.assertEqual(
            [row["state"] for row in self.engine.store.tasks(execution_id)],
            ["completed", "completed"],
        )

    def test_uncertain_provider_failure_is_not_replayed(self):
        self.provider.failure = ProviderError("openai", "timeout")
        request = self.request()
        with self.assertRaises(ExecutionFailure):
            self.engine.execute(request)
        execution_id = self.engine.store.list()[0]["execution_id"]
        self.assertEqual(self.engine.store.tasks(execution_id)[0]["state"], "uncertain")
        with self.assertRaises(ExecutionFailure):
            self.engine.execute(request)
        self.assertEqual(self.provider.calls, 1)

    def test_duplicate_active_execution_is_rejected_atomically(self):
        request = self.request()
        key = self.engine._cache_key(request, self.artifacts[0].sha256)
        first = self.engine.store.create(request, [key])
        second = self.engine.store.create(request, [key])
        self.engine.store.start(first, 1, 120)
        with self.assertRaises(ExecutionBusy):
            self.engine.store.start(second, 1, 120)

    def test_invalid_or_ignored_parameters_fail_validation(self):
        with self.assertRaises(ValidationError):
            self.request(parameters={"seed": 42})


if __name__ == "__main__":
    unittest.main()
