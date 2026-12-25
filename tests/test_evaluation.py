import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError

from portraitune.config import Settings
from portraitune.contracts.evaluation import (
    BenchmarkManifestCreateRequest,
    BenchmarkSampleContract,
    CalibrationRequestContract,
    ExperimentApprovalRequest,
    ExperimentCreateRequest,
    ExperimentCriterionContract,
    EvaluationConfigurationContract,
    GenerationObservationContract,
)
from portraitune.engine import ExecutionEngine
from portraitune.evaluation import (
    EvaluationService,
    _compare_criterion,
    _metric,
    _select_identity_threshold,
)
from portraitune.prompts import PROMPTS
from tests.helpers import photo_paths


class EvaluationContractTests(unittest.TestCase):
    def test_related_subjects_cannot_cross_manifest_partitions(self):
        with self.assertRaises(ValidationError):
            BenchmarkManifestCreateRequest(
                benchmark_id="benchmark",
                version=1,
                configurations=[_configuration()],
                samples=[
                    _sample("sample-a", "subject-a", "development", "a" * 64),
                    _sample("sample-b", "subject-a", "held_out", "b" * 64),
                ],
            )

    def test_generation_contract_rejects_cached_or_deterministic_replicates(self):
        values = _generation_values()
        values["independent_replicate"] = True
        values["cached_execution"] = True
        with self.assertRaises(ValidationError):
            GenerationObservationContract(**values)

        values["cached_execution"] = False
        values["method"] = "deterministic"
        with self.assertRaises(ValidationError):
            GenerationObservationContract(**values)


class EvaluationMechanicsTests(unittest.TestCase):
    def test_threshold_ties_choose_the_higher_fail_closed_cutoff(self):
        self.assertEqual(
            _select_identity_threshold([(0.1, 0), (0.9, 1)]),
            0.9,
        )

    def test_metrics_average_within_subject_before_grouping(self):
        metric = _metric(
            "identity_rejection_rate",
            [("subject-a", 0), ("subject-a", 1), ("subject-b", 1)],
            "rate",
            "fixture definition",
            denominator=3,
            clamp=(0.0, 1.0),
        )
        self.assertEqual(metric.value, 0.75)
        self.assertEqual(metric.observations, 3)
        self.assertEqual(metric.subjects, 2)
        self.assertEqual(metric.status, "provisional")

    def test_experiment_criterion_fails_closed_below_minimum_subject_count(self):
        values = {f"subject-{index}": 1.0 for index in range(19)}
        criterion = _compare_criterion(
            "identity_preservation", values, values, "non_inferior"
        )
        self.assertEqual(criterion.status, "insufficient_evidence")

    def test_experiment_criterion_uses_paired_subjects_and_uncertainty(self):
        champion = {f"subject-{index}": 0.8 for index in range(20)}
        challenger = {f"subject-{index}": 0.9 for index in range(20)}
        challenger["unpaired"] = 1.0
        criterion = _compare_criterion(
            "visual_quality", champion, challenger, "improve"
        )
        self.assertEqual(criterion.status, "pass")
        self.assertAlmostEqual(criterion.difference, 0.1)
        regression = _compare_criterion(
            "identity_preservation",
            {f"subject-{index}": 0.9 for index in range(20)},
            {f"subject-{index}": 0.7 for index in range(20)},
            "non_inferior",
        )
        self.assertEqual(regression.status, "fail")
        self.assertLess(regression.interval_high, 0)


class EvaluationDashboardTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.engine = ExecutionEngine(Settings(
            data_dir=self.root / "private",
            allow_paid_inference=False,
            max_spend_usd=1,
            request_cost_reserve_usd=0,
            max_inferences=20,
            max_generations=20,
            max_concurrency=1,
            timeout_seconds=2,
            max_retries=0,
        ))
        self.service = EvaluationService(self.engine)

    def test_dashboard_marks_empty_evidence_unavailable(self):
        dashboard = self.service.dashboard()
        self.assertEqual(len(dashboard.metrics), 15)
        self.assertTrue(all(item.status == "unavailable" for item in dashboard.metrics))
        self.assertEqual(dashboard.coverage.evidence_sufficiency, "unavailable")
        self.assertEqual(dashboard.calibration.status, "unavailable")

    def test_fixture_generations_block_empirical_calibration(self):
        artifacts = self.engine.artifacts.ingest(photo_paths(self.root, count=10))
        artifact = artifacts[0]
        request = BenchmarkManifestCreateRequest(
            benchmark_id="fixture-benchmark",
            version=1,
            configurations=[
                _configuration(),
                _configuration("configuration-b"),
            ],
            samples=[
                BenchmarkSampleContract(
                    sample_id="sample-1",
                    subject_group_id="subject-1",
                    partition="calibration",
                    original_artifact_id=artifact.artifact_id,
                    original_sha256=artifact.sha256,
                    instruction_ref="instruction-1",
                    editing_instructions="Use a fixture-only adjustment.",
                    generation_scope="lighting",
                )
            ],
        )
        manifest = self.service.create_manifest(request)
        self.service.store.record_generation(GenerationObservationContract(
            **_generation_values(
                benchmark_id=manifest.benchmark_id,
                manifest_version=manifest.version,
                sample_id="sample-1",
                subject_group_id="subject-1",
                evidence_origin="fixture",
                execution_status="interrupted",
            )
        ))

        result = self.service.calibrate(CalibrationRequestContract(
            benchmark_id=manifest.benchmark_id,
            manifest_version=manifest.version,
        ))
        self.assertEqual(result.status, "blocked")
        self.assertIn("Fixture results validate calibration mechanics", result.limitation)
        dashboard = self.service.dashboard()
        self.assertEqual(dashboard.coverage.fixture_generations, 1)
        self.assertEqual(dashboard.coverage.evidence_sufficiency, "insufficient")
        self.assertTrue(all(
            metric.status in {"unavailable", "provisional"}
            for metric in dashboard.metrics
        ))
        experiment = self.service.create_experiment(ExperimentCreateRequest(
            experiment_id="fixture-experiment",
            benchmark_id=manifest.benchmark_id,
            manifest_version=manifest.version,
            champion_configuration_id="configuration-a",
            challenger_configuration_id="configuration-b",
            max_generations=2,
            max_inferences=10,
            max_spend_usd=Decimal("0.10"),
            minimum_subjects=20,
        ))
        result = self.service.evaluate_experiment(experiment.experiment_id)
        self.assertEqual(result.state, "insufficient_evidence")
        with self.assertRaises(ValueError):
            self.service.promote(
                experiment.experiment_id,
                ExperimentApprovalRequest(approved_by="unapproved-fixture-reviewer"),
            )
        self.assertEqual(self.service.store.promotion_history(), [])

    def test_explicit_human_promotion_and_rollback_are_recorded(self):
        manifest = self.service.store.create_manifest(BenchmarkManifestCreateRequest(
            benchmark_id="transition-fixture",
            version=1,
            configurations=[_configuration(), _configuration("configuration-b")],
            samples=[_sample("sample-1", "subject-1", "calibration", "a" * 64)],
        ))
        experiment = self.service.create_experiment(ExperimentCreateRequest(
            experiment_id="transition-fixture",
            benchmark_id=manifest.benchmark_id,
            manifest_version=manifest.version,
            champion_configuration_id="configuration-a",
            challenger_configuration_id="configuration-b",
            max_generations=2,
            max_inferences=10,
            max_spend_usd=Decimal("0.10"),
        ))
        approval = ExperimentApprovalRequest(approved_by="fixture-reviewer")
        with self.assertRaises(ValueError):
            self.service.promote(experiment.experiment_id, approval)
        criteria = [
            ExperimentCriterionContract(
                name=name, status="pass", definition="transition mechanics fixture"
            )
            for name in (
                "identity_preservation", "authenticity", "visual_quality",
                "instruction_adherence", "provider_reliability",
                "cost_per_accepted_image",
            )
        ]
        self.service.store.update_experiment(
            experiment.experiment_id, "awaiting_human_approval", "test state",
            criteria=criteria, paired_calibration_subjects=20,
            paired_held_out_subjects=20,
        )
        with self.engine.database.connect() as connection:
            connection.execute(
                "UPDATE evaluation_runtime_state SET active_configuration_id=?",
                ("configuration-a",),
            )
        promoted = self.service.promote(experiment.experiment_id, approval)
        rolled_back = self.service.rollback(experiment.experiment_id, approval)
        self.assertEqual(promoted.action, "promote")
        self.assertEqual(rolled_back.action, "rollback")
        self.assertEqual(promoted.approved_by, "fixture-reviewer")
        self.assertEqual(rolled_back.approved_by, "fixture-reviewer")
        self.assertEqual(self.service.store.active_configuration(), "configuration-a")
        self.assertEqual(
            [event.action for event in self.service.store.promotion_history()],
            ["promote", "rollback"],
        )


def _configuration(configuration_id="configuration-a"):
    return EvaluationConfigurationContract(
        configuration_id=configuration_id,
        provider="openai",
        model="generator",
        evaluator_provider="gemini",
        evaluator_model="evaluator",
        variants_per_photo=1,
        prompt_versions={
            key: prompt.versioned_id for key, prompt in PROMPTS.items()
        },
    )


def _sample(sample_id, subject_group_id, partition, original_sha256):
    return BenchmarkSampleContract(
        sample_id=sample_id,
        subject_group_id=subject_group_id,
        partition=partition,
        original_artifact_id=f"artifact-{sample_id}",
        original_sha256=original_sha256,
        instruction_ref=f"instruction-{sample_id}",
        editing_instructions="Use a fixture-only adjustment.",
        generation_scope="lighting",
    )


def _generation_values(**changes):
    values = {
        "generation_id": str(uuid.uuid4()),
        "benchmark_id": "benchmark",
        "manifest_version": 1,
        "sample_id": "sample-1",
        "subject_group_id": "subject-1",
        "configuration_id": "configuration-a",
        "candidate_id": None,
        "output_artifact_id": None,
        "replicate_index": 1,
        "execution_id": None,
        "method": "deterministic",
        "evidence_origin": "live",
        "independent_replicate": False,
        "cached_execution": False,
        "seed": None,
        "provider": "openai",
        "requested_model": "generator",
        "served_model": None,
        "prompt_version": "P03@v1",
        "parameters_sha256": "c" * 64,
        "identity_similarity": None,
        "automated_identity_outcome": "unavailable",
        "execution_status": "interrupted",
        "cost_status": "unavailable",
        "cost_usd": None,
        "latency_ms": None,
        "created_at": datetime.now(timezone.utc),
    }
    values.update(changes)
    return values
