import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from portraitune.config import Settings
from portraitune.contracts.optimization import OptimizationRequestContract
from portraitune.engine import ExecutionEngine
from portraitune.local_api import LocalApi
from portraitune.optimization import OptimizationService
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


if __name__ == "__main__":
    unittest.main()
