import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from portraitune.config import Settings
from portraitune.contracts.optimization import OptimizationRequestContract
from portraitune.engine import ExecutionEngine
from portraitune.identity import IdentityEvidence, IdentityEvidenceStatus
from portraitune.optimization import (
    EngineInferenceGateway,
    InferenceResult,
    OptimizationService,
)
from tests.helpers import image_bytes
from portraitune.providers.base import ProviderResult


class FixtureIdentity:
    load_status = "fixture_verified"
    threshold = 0.363

    def __init__(self, status=IdentityEvidenceStatus.MATCH):
        self.status = status

    def compare(self, original, candidate):
        return IdentityEvidence(self.status, 1, 1, 0.95, self.threshold)


class FixtureGateway:
    fixture = True

    def __init__(
        self, *, malformed=None, identity_verdict="same_person",
        unauthorized=False, candidate_wins=True, method="deterministic",
    ):
        self.malformed = malformed
        self.identity_verdict = identity_verdict
        self.unauthorized = unauthorized
        self.candidate_wins = candidate_wins
        self.method = method
        self.calls = []
        self.p03_prompts = []
        self.p06_params = []

    def analyze(self, prompt_id, parameters, sheet, references, provider, model):
        self.calls.append(prompt_id)
        if prompt_id == "P01":
            value = {"assessments": [
                {
                    "photo_id": item, "composition": "clear framing",
                    "lighting": "slightly dim", "expression": "natural",
                    "clothing": "casual", "background": "neutral",
                    "authenticity": "credible", "profile_suitability": 0.8,
                    "face_count": 1, "confidence": 0.99,
                }
                for item in parameters["photo_ids"]
            ]}
        elif prompt_id == "P02":
            value = {"plans": [
                {
                    "photo_id": item["photo_id"], "priority": 1,
                    "method": self.method, "rationale": "Improve exposure.",
                    "adjustments": {"brightness": 1.05} if self.method == "deterministic" else {},
                    **({
                        "instructions": "Adjust exposure and white balance evenly.",
                        "generation_scope": "lighting",
                    } if self.method == "generative" else {}),
                }
                for item in parameters["assessments"]
            ]}
        elif prompt_id == "P04":
            value = {"assessments": [
                {
                    "photo_id": item, "verdict": self.identity_verdict,
                    "face_structure_preserved": "yes",
                    "recognizable_features_preserved": "yes",
                    "body_proportions_preserved": "yes",
                    "apparent_age_preserved": "yes", "confidence": 0.99,
                }
                for item in parameters["photo_ids"]
            ]}
        elif prompt_id == "P05":
            value = {"assessments": [
                {
                    "photo_id": item, "realism": "realistic",
                    "artifact_severity": "none", "instruction_adherence": "pass",
                    "authenticity": "credible",
                    "unauthorized_modifications": ["age"] if self.unauthorized else [],
                    "improvement_score": 0.9, "confidence": 0.99,
                }
                for item in parameters["candidate_instructions"]
            ]}
        elif prompt_id == "P06":
            self.p06_params.append(parameters)
            value = {"comparisons": [
                {
                    "pair_id": pair_id,
                    "winner": (
                        ("left" if sheet.left_candidate[pair_id] else "right")
                        if self.candidate_wins
                        else ("right" if sheet.left_candidate[pair_id] else "left")
                    ),
                    "confidence": 0.99, "rationale": "The candidate is more suitable.",
                }
                for pair_id in parameters["pair_ids"]
            ]}
        elif prompt_id == "P07":
            value = {
                "ranked_photo_ids": list(parameters["photo_ids"]),
                "complementary_coverage": ["portrait"], "confidence": 0.99,
            }
        else:
            value = {"proposals": []}
        content = json.dumps(value)
        if prompt_id == self.malformed:
            content = '{"assessments":[],"assessments":[]}'
        return InferenceResult(
            content, f"fixture-{prompt_id}-{len(self.calls)}", provider, model,
            model, None, "not_applicable", prompt_id,
        )

    def edit(self, prompt, artifact_id, provider, model, *, independent=False):
        self.calls.append("P03")
        self.p03_prompts.append(prompt)
        source = self.engine.artifacts.read(artifact_id)[1]
        return InferenceResult(
            source, f"fixture-P03-{len(self.calls)}", provider, model, model,
            None, "not_applicable", "P03", independent=independent,
        )


class FixtureProvider:
    def __init__(self, name):
        self.name = name
        self.calls = 0

    def analyze(self, model, prompt, image, media_type):
        self.calls += 1
        if "Assess each labeled dating-profile" in prompt:
            value = {"assessments": [{
                "photo_id": "PHOTO-01", "composition": "clear",
                "lighting": "slightly dim", "expression": "natural",
                "clothing": "casual", "background": "neutral",
                "authenticity": "credible", "profile_suitability": 0.8,
                "face_count": 1, "confidence": 0.99,
            }]}
        elif "Create a prioritized" in prompt:
            value = {"plans": [{
                "photo_id": "PHOTO-01", "priority": 1, "method": "deterministic",
                "rationale": "Improve exposure.", "adjustments": {"brightness": 1.05},
            }]}
        elif "Compare each clearly labeled" in prompt:
            value = {"assessments": [{
                "photo_id": "PHOTO-01", "verdict": "same_person",
                "face_structure_preserved": "yes",
                "recognizable_features_preserved": "yes",
                "body_proportions_preserved": "yes",
                "apparent_age_preserved": "yes", "confidence": 0.99,
            }]}
        elif "For each labeled candidate" in prompt:
            value = {"assessments": [{
                "photo_id": "PHOTO-01", "realism": "realistic",
                "artifact_severity": "none", "instruction_adherence": "pass",
                "authenticity": "credible", "unauthorized_modifications": [],
                "improvement_score": 0.9, "confidence": 0.99,
            }]}
        elif "Conduct a blind" in prompt:
            encoded = prompt.split("Pair IDs: ", 1)[1].split(". Return", 1)[0]
            pair_id = json.loads(encoded)[0]
            value = {"comparisons": [{
                "pair_id": pair_id, "winner": "left", "confidence": 0.99,
                "rationale": "Fixture selection.",
            }]}
        elif "Select and order" in prompt:
            encoded = prompt.split("Expected photo_ids: ", 1)[1].split(". Return", 1)[0]
            photo_id = json.loads(encoded)[0]
            value = {
                "ranked_photo_ids": [photo_id],
                "complementary_coverage": ["portrait"], "confidence": 0.99,
            }
        else:
            value = {"proposals": []}
        return ProviderResult(
            self.name, model, model + "-served", text=json.dumps(value),
            input_tokens=100, output_tokens=20, cost_usd=Decimal("0.01"),
        )

    def edit(self, model, prompt, image, media_type):
        self.calls += 1
        return ProviderResult(self.name, model, model + "-served", image=image)


class OptimizationPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.settings = Settings(
            data_dir=root / "private",
            allow_paid_inference=False,
            max_spend_usd=Decimal("0"),
            request_cost_reserve_usd=Decimal("0"),
            max_inferences=20,
            max_generations=20,
            max_concurrency=1,
            timeout_seconds=2,
            max_retries=0,
            identity_threshold=0.363,
            evaluation_confidence_threshold=0.8,
        )
        self.engine = ExecutionEngine(self.settings)
        self.original = self.engine.artifacts.add(
            image_bytes(color=(80, 120, 160)), "original", "image/png", ".png"
        )

    def request(self, **changes):
        value = {
            "artifact_ids": [self.original.artifact_id],
            "provider": "openai", "model": "generator-fixture",
            "evaluator_provider": "gemini", "evaluator_model": "evaluator-fixture",
            "variants_per_photo": 1,
        }
        value.update(changes)
        return OptimizationRequestContract.model_validate(value)

    def run_pipeline(
        self, gateway=None, identity=None, settings=None, request=None,
    ):
        engine = self.engine
        if settings:
            engine.settings = settings
        gateway = gateway or FixtureGateway()
        gateway.engine = engine
        service = OptimizationService(
            engine, gateway=gateway, identity=identity or FixtureIdentity()
        )
        run_id = service.create_run(request or self.request())
        result = service.run(run_id, request or self.request())
        return service, result, gateway

    def test_full_fixture_pipeline_persists_candidate_provenance_and_portfolio(self):
        service, result, gateway = self.run_pipeline()
        self.assertEqual(result["state"], "completed", result)
        self.assertEqual(gateway.calls, ["P01", "P02", "P04", "P05", "P06", "P07"])
        candidate = result["candidates"][0]
        self.assertTrue(candidate["recommended"])
        self.assertEqual(candidate["status"], "pending_review")
        self.assertEqual(candidate["local_identity"]["status"], "match")
        self.assertIn("P06", candidate["provenance"]["prompt_versions"])
        self.assertEqual(candidate["provenance"]["input_artifact_ids"], [self.original.artifact_id])
        self.assertEqual(len(candidate["provenance"]["input_sha256"]), 64)
        self.assertEqual(result["portfolio"][0]["artifact_id"], self.original.artifact_id)
        self.assertTrue(result["portfolio"][0]["is_original"])
        self.assertIsNone(result["portfolio"][0]["candidate_id"])
        self.assertEqual(service.store.get_run(result["run_id"])["state"], "completed")
        self.assertEqual(len(self.engine.artifacts.originals()), 1)

    def test_paid_path_uses_m1_execution_budget_cache_and_provenance_with_fakes(self):
        settings = self.settings.model_copy(update={
            "allow_paid_inference": True,
            "max_spend_usd": Decimal("1"),
            "request_cost_reserve_usd": Decimal("0.01"),
            "openai_api_key": "fixture-only",
            "gemini_api_key": "fixture-only",
        })
        self.engine.settings = settings
        generator = FixtureProvider("openai")
        evaluator = FixtureProvider("gemini")
        self.engine.provider_map = {"openai": generator, "gemini": evaluator}
        service = OptimizationService(
            self.engine,
            gateway=EngineInferenceGateway(self.engine),
            identity=FixtureIdentity(IdentityEvidenceStatus.MODEL_UNAVAILABLE),
        )
        request = self.request()
        run_id = service.create_run(request)
        result = service.run(run_id, request)
        self.assertIn(result["state"], {"manual_review", "rejected"})
        self.assertEqual(generator.calls + evaluator.calls, 7)
        candidate = result["candidates"][0]
        self.assertEqual(candidate["local_identity"]["status"], "model_unavailable")
        self.assertEqual(len(candidate["provenance"]["execution_ids"]), 7)
        executions = self.engine.store.list()
        self.assertEqual(len(executions), 7)
        for execution in executions:
            task = self.engine.store.tasks(execution["execution_id"])[0]
            provenance = self.engine.store.task_provenance(task["task_id"])
            self.assertIsNotNone(provenance)
            self.assertEqual(len(provenance["input_sha256"]), 64)
            self.assertTrue(provenance["input_artifact_ids"])
            self.assertEqual(provenance["cost_status"], "measured")

    def test_generation_is_bounded_and_p03_is_parameterized(self):
        _, result, gateway = self.run_pipeline(gateway=FixtureGateway(method="generative"))
        self.assertEqual(result["state"], "completed", result)
        self.assertEqual(gateway.calls.count("P03"), 1)
        self.assertIn("Adjust exposure", gateway.p03_prompts[0])
        self.assertIn("lighting", gateway.p03_prompts[0])
        self.assertIn("P03", result["candidates"][0]["provenance"]["prompt_versions"])

    def test_missing_embedding_evidence_requires_human_review(self):
        _, result, _ = self.run_pipeline(
            identity=FixtureIdentity(IdentityEvidenceStatus.MODEL_UNAVAILABLE)
        )
        candidate = result["candidates"][0]
        self.assertEqual(candidate["status"], "manual_review")
        self.assertFalse(candidate["recommended"])
        self.assertEqual(candidate["local_identity"]["status"], "model_unavailable")
        self.assertIn("local_embedding_unavailable", candidate["warnings"])

    def test_conflicting_identity_evaluations_escalate_to_human_review(self):
        _, result, _ = self.run_pipeline(
            identity=FixtureIdentity(IdentityEvidenceStatus.DRIFT)
        )
        self.assertEqual(result["candidates"][0]["status"], "manual_review")
        self.assertIn(
            "conflicting_identity_evaluations",
            result["candidates"][0]["warnings"],
        )

    def test_agreed_identity_drift_rejects_candidate_and_retains_original(self):
        _, result, _ = self.run_pipeline(
            identity=FixtureIdentity(IdentityEvidenceStatus.DRIFT),
            gateway=FixtureGateway(identity_verdict="different_person"),
        )
        candidate = result["candidates"][0]
        self.assertEqual(candidate["status"], "rejected")
        self.assertIn("identity_drift", candidate["rejection_reasons"])
        self.assertTrue(result["portfolio"][0]["is_original"])
        self.assertEqual(result["portfolio"][0]["artifact_id"], self.original.artifact_id)

    def test_unauthorized_modification_rejects_candidate(self):
        _, result, gateway = self.run_pipeline(gateway=FixtureGateway(unauthorized=True))
        candidate = result["candidates"][0]
        self.assertEqual(candidate["status"], "rejected")
        self.assertIn("unauthorized_modification", candidate["rejection_reasons"])
        self.assertTrue(result["portfolio"][0]["is_original"])
        self.assertIn("P08", gateway.calls)
        self.assertIn("prompt_improvement_proposals", result["report"])
        self.assertIn("P01", result["report"]["prompt_versions"])

    def test_blind_evaluator_gets_no_generation_reasoning_or_provenance(self):
        _, _, gateway = self.run_pipeline()
        self.assertEqual(set(gateway.p06_params[0]), {"pair_ids"})
        self.assertNotIn("generation_reasoning", str(gateway.p06_params))
        self.assertNotIn("provenance", str(gateway.p06_params).lower())

    def test_malformed_assessment_response_fails_safely_and_retains_original(self):
        _, result, gateway = self.run_pipeline(gateway=FixtureGateway(malformed="P01"))
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["error_code"], "malformed_response")
        self.assertEqual(gateway.calls, ["P01"])
        self.assertEqual(result["portfolio"][0]["artifact_id"], self.original.artifact_id)

    def test_underfunded_run_stops_before_any_inference(self):
        settings = self.settings.model_copy(update={"max_inferences": 5})
        _, result, gateway = self.run_pipeline(settings=settings)
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["error_code"], "budget_exceeded")
        self.assertEqual(gateway.calls, [])
        self.assertEqual(result["portfolio"][0]["artifact_id"], self.original.artifact_id)

    def test_no_face_assessment_escalates_and_retains_original(self):
        gateway = FixtureGateway()
        gateway.no_face = True
        original_analyze = gateway.analyze

        def analyze(prompt_id, parameters, sheet, references, provider, model):
            result = original_analyze(prompt_id, parameters, sheet, references, provider, model)
            if prompt_id == "P01":
                value = json.loads(result.content)
                value["assessments"][0]["face_count"] = 0
                return InferenceResult(
                    json.dumps(value), result.execution_id, provider, model, model,
                    None, "not_applicable", prompt_id,
                )
            return result

        gateway.analyze = analyze
        _, result, _ = self.run_pipeline(gateway=gateway)
        self.assertEqual(result["state"], "manual_review")
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["portfolio"][0]["artifact_id"], self.original.artifact_id)
        self.assertIn(
            "face_not_detected",
            result["report"]["original_retention_reasons"][self.original.artifact_id],
        )


if __name__ == "__main__":
    unittest.main()
