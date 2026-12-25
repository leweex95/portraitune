import json
import tempfile
import unittest
import uuid
from decimal import Decimal
from pathlib import Path

from portraitune.config import Settings
from portraitune.contracts.evaluation import (
    BenchmarkManifestCreateRequest,
    BenchmarkSampleContract,
    EvaluationConfigurationContract,
)
from portraitune.contracts.optimization import OptimizationRequestContract
from portraitune.engine import ExecutionEngine
from portraitune.local_api import LocalApi, _handler
from portraitune.optimization import OptimizationService
from portraitune.prompts import PROMPTS
from tests.helpers import image_bytes
from tests.test_optimization import FixtureGateway, FixtureIdentity


class LocalApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.private = Path(self.temp.name) / "private"
        settings = Settings(
            data_dir=self.private,
            allow_paid_inference=False,
            max_spend_usd=Decimal("0"),
            request_cost_reserve_usd=Decimal("0"),
            max_inferences=20,
            max_generations=20,
            max_concurrency=1,
            timeout_seconds=2,
            max_retries=0,
        )
        self.engine = ExecutionEngine(settings)
        gateway = FixtureGateway()
        gateway.engine = self.engine
        service = OptimizationService(
            self.engine, gateway=gateway, identity=FixtureIdentity()
        )
        self.api = LocalApi(self.engine, service=service, async_optimizations=False)
        self.addCleanup(self.api.close)
        self.origin = "http://127.0.0.1:4173"

    def request(self, method, path, body=b"", content_type="application/json", origin=None):
        headers = {"Content-Type": content_type}
        if origin:
            headers["Origin"] = origin
        return self.api.dispatch(method, path, headers, body)

    def test_disconnected_local_client_does_not_log_a_server_traceback(self):
        class DisconnectedWriter:
            def write(self, content):
                raise ConnectionAbortedError("client closed the connection")

        handler_type = _handler(self.api)
        handler = handler_type.__new__(handler_type)
        handler.api = self.api
        handler.command = "GET"
        handler.path = "/api/v1/contracts"
        handler.headers = {"Host": "127.0.0.1"}
        handler.client_address = ("127.0.0.1", 12345)
        handler.rfile = None
        handler.wfile = DisconnectedWriter()
        handler.send_response = lambda status: None
        handler.send_header = lambda name, value: None
        handler.end_headers = lambda: None

        handler.do_GET()

    def test_ingestion_optimization_review_comparison_and_portfolio_workflow(self):
        original_bytes = image_bytes()
        status, headers, payload = self.request(
            "POST", "/api/v1/photos", original_bytes, "image/png", self.origin
        )
        self.assertEqual(status, 201)
        self.assertEqual(headers["Access-Control-Allow-Origin"], self.origin)
        original = json.loads(payload)
        self.assertNotIn(str(self.private), payload.decode())
        self.assertEqual(original["media_type"], "image/png")

        status, _, inventory = self.request(
            "GET", "/api/v1/photos", origin=self.origin
        )
        self.assertEqual(status, 200)
        photo = json.loads(inventory)["photos"][0]
        self.assertEqual(photo["artifact_id"], original["artifact_id"])

        request = OptimizationRequestContract(
            artifact_ids=[original["artifact_id"]],
            provider="openai", model="fixture-generator",
            evaluator_provider="gemini", evaluator_model="fixture-evaluator",
        )
        status, _, queued = self.request(
            "POST", "/api/v1/optimizations",
            request.model_dump_json().encode(), origin=self.origin,
        )
        self.assertEqual(status, 200)
        run_id = json.loads(queued)["run_id"]
        status, _, response = self.request(
            "GET", f"/api/v1/optimizations/{run_id}", origin=self.origin
        )
        self.assertEqual(status, 200)
        run = json.loads(response)
        self.assertEqual(run["state"], "completed")
        candidate = run["candidates"][0]
        self.assertEqual(candidate["status"], "pending_review")
        self.assertEqual(run["portfolio"][0]["artifact_id"], original["artifact_id"])
        self.assertTrue(run["portfolio"][0]["is_original"])
        self.assertIsNone(run["portfolio"][0]["candidate_id"])

        review_body = json.dumps({"decision": "accepted", "note": "Reviewed locally"}).encode()
        status, _, accepted = self.request(
            "POST", f"/api/v1/candidates/{candidate['candidate_id']}/review",
            review_body, origin=self.origin,
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(accepted)["status"], "accepted")

        item = {
            "artifact_id": candidate["artifact_id"],
            "source_artifact_id": original["artifact_id"],
            "candidate_id": candidate["candidate_id"],
            "position": 1,
            "selected": True,
            "is_original": False,
        }
        status, _, portfolio = self.request(
            "PUT", f"/api/v1/optimizations/{run_id}/portfolio",
            json.dumps({"items": [item]}).encode(), origin=self.origin,
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(portfolio)["items"][0]["artifact_id"], candidate["artifact_id"])

        status, _, fetched = self.request(
            "GET", f"/api/v1/photos/{original['artifact_id']}/image",
            content_type="application/json", origin=self.origin,
        )
        self.assertEqual(status, 200)
        self.assertEqual(fetched, original_bytes)

    def test_contract_endpoint_serves_canonical_versioned_schema(self):
        status, _, body = self.request(
            "GET", "/api/v1/contracts/optimization-request.schema.json"
        )
        self.assertEqual(status, 200)
        schema = json.loads(body)
        self.assertEqual(schema["title"], "OptimizationRequestContract")
        self.assertIn("evaluator_model", schema["properties"])
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")

    def test_external_origins_and_malformed_media_fail_closed(self):
        status, _, body = self.request(
            "GET", "/api/v1/photos", origin="https://attacker.invalid"
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body)["code"], "origin_denied")
        status, _, body = self.request(
            "POST", "/api/v1/photos", b"not an image", "image/png", self.origin
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["code"], "invalid_request")

    def test_candidate_cannot_enter_portfolio_before_explicit_acceptance(self):
        _, _, original_body = self.request(
            "POST", "/api/v1/photos", image_bytes(), "image/png"
        )
        artifact_id = json.loads(original_body)["artifact_id"]
        request = OptimizationRequestContract(
            artifact_ids=[artifact_id], provider="openai", model="fixture-generator",
            evaluator_provider="gemini", evaluator_model="fixture-evaluator",
        )
        _, _, queued = self.request(
            "POST", "/api/v1/optimizations", request.model_dump_json().encode()
        )
        run_id = json.loads(queued)["run_id"]
        run = json.loads(self.request("GET", f"/api/v1/optimizations/{run_id}")[2])
        candidate = run["candidates"][0]
        item = {
            "artifact_id": candidate["artifact_id"],
            "source_artifact_id": artifact_id,
            "candidate_id": candidate["candidate_id"],
            "position": 1,
            "selected": True,
            "is_original": False,
        }
        status, _, error = self.request(
            "PUT", f"/api/v1/optimizations/{run_id}/portfolio",
            json.dumps({"items": [item]}).encode(),
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(error)["code"], "invalid_request")

    def test_fixture_benchmark_run_is_recorded_as_provisional_evidence(self):
        _, _, uploaded = self.request(
            "POST", "/api/v1/photos", image_bytes(), "image/png"
        )
        original = json.loads(uploaded)
        config = EvaluationConfigurationContract(
            configuration_id="fixture-config",
            provider="openai",
            model="fixture-generator",
            evaluator_provider="gemini",
            evaluator_model="fixture-evaluator",
            variants_per_photo=1,
            prompt_versions={
                key: prompt.versioned_id for key, prompt in PROMPTS.items()
            },
        )
        manifest_request = BenchmarkManifestCreateRequest(
            benchmark_id="fixture-benchmark",
            version=1,
            configurations=[config],
            samples=[
                BenchmarkSampleContract(
                    sample_id="fixture-sample",
                    subject_group_id="fixture-subject",
                    partition="calibration",
                    original_artifact_id=original["artifact_id"],
                    original_sha256=original["sha256"],
                    instruction_ref="fixture-instruction",
                    editing_instructions="Make a bounded fixture-only lighting change.",
                    generation_scope="lighting",
                )
            ],
        )
        status, _, receipt_body = self.request(
            "POST",
            "/api/v1/evaluation/manifests",
            manifest_request.model_dump_json().encode(),
        )
        self.assertEqual(status, 201)
        receipt = json.loads(receipt_body)
        self.assertEqual(receipt["benchmark_id"], "fixture-benchmark")
        self.assertEqual(receipt["version"], 1)
        self.assertEqual(len(receipt["content_sha256"]), 64)

        request = OptimizationRequestContract(
            artifact_ids=[original["artifact_id"]],
            provider="openai",
            model="fixture-generator",
            evaluator_provider="gemini",
            evaluator_model="fixture-evaluator",
            variants_per_photo=1,
            benchmark_id="fixture-benchmark",
            benchmark_version=1,
            configuration_id="fixture-config",
            independent_generations=True,
        )
        status, _, response = self.request(
            "POST", "/api/v1/optimizations",
            request.model_dump_json().encode(),
        )
        self.assertEqual(status, 200)
        run_id = json.loads(response)["run_id"]
        status, _, run_body = self.request(
            "GET", f"/api/v1/optimizations/{run_id}"
        )
        self.assertEqual(status, 200)
        run = json.loads(run_body)
        self.assertEqual(run["report"]["benchmark_evidence_status"], "recorded")

        status, _, dashboard_body = self.request(
            "GET", "/api/v1/evaluation/dashboard"
        )
        self.assertEqual(status, 200)
        dashboard = json.loads(dashboard_body)
        self.assertEqual(dashboard["coverage"]["fixture_generations"], 1)
        self.assertEqual(dashboard["coverage"]["evidence_sufficiency"], "insufficient")
        self.assertEqual(dashboard["calibration"]["status"], "blocked")
        self.assertIn("Fixture results validate calibration mechanics", dashboard["calibration"]["limitation"])
        self.assertTrue(all(
            item["status"] in {"unavailable", "provisional"}
            for item in dashboard["metrics"]
        ))
        candidate_id = run["candidates"][0]["candidate_id"]
        status, _, task_body = self.request(
            "POST",
            "/api/v1/evaluation/blind-pairs",
            json.dumps({
                "candidate_id": candidate_id,
                "reviewer_id": "fixture-reviewer",
            }).encode(),
        )
        self.assertEqual(status, 201)
        task = json.loads(task_body)
        pair_id = task["pair_id"]
        status, _, review_status_body = self.request(
            "POST",
            "/api/v1/evaluation/review-status",
            json.dumps({"reviewer_id": "fixture-reviewer"}).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(review_status_body), {
            "schema_version": "1.0",
            "human_judged_candidate_ids": [],
            "blind_preferred_candidate_ids": [],
        })

        wrong_reviewer = json.dumps({
            "reviewer_id": "different-fixture-reviewer",
            "winner": "left",
        }).encode()
        status, _, conflict = self.request(
            "POST",
            f"/api/v1/evaluation/blind-pairs/{pair_id}/judgment",
            wrong_reviewer,
        )
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(conflict)["code"], "evidence_conflict")

        status, headers, image = self.request(
            "GET",
            f"/api/v1/evaluation/blind-pairs/{pair_id}/images/left",
            content_type="application/json",
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertTrue(image)

        generation = self.api.evaluation.store.generation_for_candidate(candidate_id)
        blinded_sides = []
        for side in (0, 1):
            task = self.api.evaluation.store.create_blind_pair(
                generation,
                original["artifact_id"],
                f"fixture-reviewer-{side}",
                random_bytes=lambda _: f"fixture-pair-{uuid.uuid4().hex}",
                random_side=lambda _, selected=side: selected,
            )
            with self.engine.database.connect() as connection:
                row = connection.execute(
                    "SELECT candidate_on_left FROM blind_review_pairs WHERE pair_id=?",
                    (task.pair_id,),
                ).fetchone()
            blinded_sides.append(bool(row["candidate_on_left"]))
        self.assertEqual(blinded_sides, [False, True])


if __name__ == "__main__":
    unittest.main()
