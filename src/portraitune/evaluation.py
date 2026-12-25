"""Reproducible benchmark evidence, calibration, metrics, and promotion gates."""

import hashlib
import json
import math
import random
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from statistics import mean, variance
from typing import Literal

from .contracts.evaluation import (
    BenchmarkManifestContract,
    BenchmarkManifestCreateRequest,
    BlindPairCreateRequest,
    BlindPreferenceRequest,
    CalibrationRequestContract,
    CalibrationSummaryContract,
    EvaluationCoverageContract,
    EvaluationDashboardContract,
    EvaluationReviewStatusContract,
    EvaluationReviewStatusRequest,
    ExecutionHistoryContract,
    ExperimentApprovalRequest,
    ExperimentCreateRequest,
    ExperimentCriterionContract,
    ExperimentSummaryContract,
    GenerationObservationContract,
    HumanEvaluationJudgmentContract,
    HumanEvaluationJudgmentRequest,
    MetricResultContract,
    ProviderModelSummaryContract,
    PromotionEventContract,
)
from .contracts.optimization import OptimizationRequestContract
from .evaluation_store import EvaluationStore
from .optimization_store import OptimizationStore
from .prompts import PROMPTS


_MIN_REVIEWED_SUBJECTS = 20
_MIN_PER_CLASS = 5
_PROMPT_VERSIONS = {key: value.versioned_id for key, value in PROMPTS.items()}


class EvaluationService:
    def __init__(self, engine):
        self.engine = engine
        self.store = EvaluationStore(engine.database)
        self.optimizations = OptimizationStore(engine.database)

    def create_manifest(
        self, request: BenchmarkManifestCreateRequest
    ) -> BenchmarkManifestContract:
        for sample in request.samples:
            artifact = self.engine.artifacts.get(sample.original_artifact_id)
            if artifact.kind != "original" or artifact.sha256 != sample.original_sha256:
                raise ValueError("benchmark samples must reference immutable original artifacts")
        for config in request.configurations:
            if config.prompt_versions != _PROMPT_VERSIONS:
                raise ValueError("benchmark configuration references unsupported prompt versions")
        return self.store.create_manifest(request)

    def validate_optimization_request(self, request: OptimizationRequestContract) -> None:
        if not request.benchmark_id:
            return
        manifest = self.store.manifest(request.benchmark_id, request.benchmark_version or 0)
        config = _find_configuration(manifest, request.configuration_id or "")
        if (
            request.provider != config.provider
            or request.model != config.model
            or request.evaluator_provider != config.evaluator_provider
            or request.evaluator_model != config.evaluator_model
            or request.variants_per_photo != config.variants_per_photo
        ):
            raise ValueError("optimization request differs from its immutable benchmark configuration")
        samples = {sample.original_artifact_id: sample for sample in manifest.samples}
        for artifact_id in request.artifact_ids:
            if artifact_id not in samples:
                raise ValueError("optimization input is not registered in the benchmark manifest")
            artifact = self.engine.artifacts.get(artifact_id)
            if artifact.sha256 != samples[artifact_id].original_sha256:
                raise ValueError("benchmark input hash changed after manifest creation")
        if request.experiment_id:
            experiment = self.store.experiment(request.experiment_id)
            if (
                experiment.benchmark_id != manifest.benchmark_id
                or experiment.manifest_version != manifest.version
                or experiment.challenger_configuration_id != config.configuration_id
            ):
                raise ValueError("experiment runs must use the registered challenger configuration")

    def benchmark_plans(self, request: OptimizationRequestContract) -> dict[str, dict]:
        if not request.benchmark_id:
            return {}
        manifest = self.store.manifest(request.benchmark_id, request.benchmark_version or 0)
        samples = {
            sample.original_artifact_id: sample for sample in manifest.samples
        }
        return {
            artifact_id: {
                "photo_id": artifact_id,
                "priority": 1,
                "method": "generative",
                "rationale": f"Pinned benchmark instruction {samples[artifact_id].instruction_ref}.",
                "adjustments": {},
                "instructions": samples[artifact_id].editing_instructions,
                "generation_scope": samples[artifact_id].generation_scope,
            }
            for artifact_id in request.artifact_ids
        }

    def reserve_experiment_run(
        self, experiment_id: str, run_id: str, request: OptimizationRequestContract
    ) -> None:
        generations = len(request.artifact_ids) * request.variants_per_photo
        inferences = 6 + generations
        spend = self.engine.settings.request_cost_reserve_usd * inferences
        self.store.reserve_experiment_run(
            experiment_id, run_id, generations, inferences, spend
        )

    def experiment_run_budget(self, run_id: str):
        return self.store.experiment_run_budget(run_id)

    def record_candidates(
        self, request: OptimizationRequestContract, candidates: list[dict],
        *, fixture_mode: bool = False,
    ) -> None:
        if not request.benchmark_id:
            return
        manifest = self.store.manifest(request.benchmark_id, request.benchmark_version or 0)
        for candidate in candidates:
            sample = next(
                item for item in manifest.samples
                if item.original_artifact_id == candidate["source_artifact_id"]
            )
            generation_id = candidate["provenance"].get("generation_execution_id")
            execution = None
            task = None
            provenance = None
            cached = bool(candidate["provenance"].get("cached_execution", False))
            independent = bool(candidate["provenance"].get("independent_replicate", False))
            if generation_id and not fixture_mode:
                execution = self.engine.store.get(generation_id)
                tasks = self.engine.store.tasks(generation_id)
                task = tasks[0] if tasks else None
                if task:
                    provenance = self.engine.store.task_provenance(task["task_id"])
                if (
                    execution["operation"] != "edit"
                    or execution["prompt_version"] != _PROMPT_VERSIONS["P03"]
                    or not task
                ):
                    raise ValueError("candidate generation provenance is not a P03 edit execution")
                cached = bool(task["cache_hit"])
                independent = bool(execution["independent"]) and not cached
                if request.independent_generations and candidate["method"] == "generative":
                    if not independent:
                        raise ValueError("benchmark replicate was cached or not independently executed")
                    if execution["prompt"] != _expected_benchmark_prompt(
                        sample.editing_instructions, sample.generation_scope
                    ):
                        raise ValueError("benchmark replicate prompt does not match the manifest")
            elif generation_id and fixture_mode:
                cached = bool(candidate["provenance"].get("cached_execution", False))
                independent = bool(
                    candidate["provenance"].get("independent_replicate", False)
                ) and not cached
            if candidate["method"] == "generative" and not generation_id:
                raise ValueError("generative benchmark candidate has no provider execution provenance")
            identity = candidate["identity"]
            if "identity_drift" in candidate["rejection_reasons"]:
                identity_outcome = "not_preserved"
            elif (
                identity["verdict"] == "same_person"
                and candidate["local_identity"]["status"] == "match"
            ):
                identity_outcome = "preserved"
            elif identity["verdict"] == "uncertain":
                identity_outcome = "unavailable"
            else:
                identity_outcome = "uncertain"
            prompt = execution["prompt"] if execution else _expected_benchmark_prompt(
                sample.editing_instructions, sample.generation_scope
            )
            latency = provenance.get("latency_ms") if provenance else None
            cost = provenance.get("cost_usd") if provenance else None
            cost_status = provenance.get("cost_status", "not_applicable") if provenance else (
                "not_applicable" if candidate["method"] == "deterministic" else "unavailable"
            )
            observation = GenerationObservationContract(
                generation_id=str(uuid.uuid4()),
                benchmark_id=manifest.benchmark_id,
                manifest_version=manifest.version,
                sample_id=sample.sample_id,
                subject_group_id=sample.subject_group_id,
                configuration_id=request.configuration_id or "",
                candidate_id=candidate["candidate_id"],
                output_artifact_id=candidate["artifact_id"],
                replicate_index=self.store.next_replicate_index(
                    manifest.benchmark_id, manifest.version, sample.sample_id,
                    request.configuration_id or "",
                ),
                execution_id=generation_id,
                method=candidate["method"],
                evidence_origin="fixture" if fixture_mode else "live",
                independent_replicate=independent if candidate["method"] == "generative" else False,
                cached_execution=cached,
                seed=None,
                provider=(
                    execution["provider"] if execution
                    else candidate["provenance"]["provider"]
                ),
                requested_model=(
                    execution["requested_model"] if execution
                    else candidate["provenance"]["requested_model"]
                ),
                served_model=(
                    provenance.get("served_model") if provenance
                    else candidate["provenance"].get("served_model")
                ),
                prompt_version=(
                    execution["prompt_version"] if execution
                    else candidate["provenance"]["prompt_versions"].get("P03", "not_applicable")
                ),
                parameters_sha256=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                identity_similarity=candidate["local_identity"]["similarity"],
                automated_identity_outcome=identity_outcome,
                execution_status="completed",
                cost_status=cost_status,
                cost_usd=Decimal(cost) if cost is not None else None,
                latency_ms=latency,
                created_at=datetime.now(timezone.utc),
            )
            self.store.record_generation(observation)

    def add_human_judgment(
        self, request: HumanEvaluationJudgmentRequest
    ) -> HumanEvaluationJudgmentContract:
        generation = self.store.generation_for_candidate(request.candidate_id)
        manifest = self.store.manifest(
            generation.benchmark_id, generation.manifest_version
        )
        judgment = self.store.add_judgment(generation, request, manifest)
        if (
            request.identity_preservation == "not_preserved"
            or request.authenticity == "misleading"
        ):
            for experiment in self.store.experiments():
                if (
                    experiment.benchmark_id == generation.benchmark_id
                    and experiment.manifest_version == generation.manifest_version
                    and experiment.challenger_configuration_id
                    == generation.configuration_id
                    and experiment.state in {"planned", "running"}
                ):
                    self.store.update_experiment(
                        experiment.experiment_id,
                        "rejected",
                        "Challenger stopped early after a human identity or authenticity failure.",
                    )
        return judgment

    def review_status(
        self, request: EvaluationReviewStatusRequest
    ) -> EvaluationReviewStatusContract:
        human_judged, blind_preferred = self.store.review_status(request.reviewer_id)
        return EvaluationReviewStatusContract(
            human_judged_candidate_ids=human_judged,
            blind_preferred_candidate_ids=blind_preferred,
        )

    def create_blind_review_task(self, request: BlindPairCreateRequest):
        generation = self.store.generation_for_candidate(request.candidate_id)
        manifest = self.store.manifest(
            generation.benchmark_id, generation.manifest_version
        )
        sample = next(item for item in manifest.samples if item.sample_id == generation.sample_id)
        return self.store.create_blind_pair(
            generation, sample.original_artifact_id, request.reviewer_id
        )

    def blind_review_image(self, pair_id: str, side: str) -> tuple[str, bytes]:
        artifact_id, _ = self.store.blind_image(pair_id, side)
        artifact, data = self.engine.artifacts.read(artifact_id)
        return artifact.media_type, data

    def add_blind_preference(self, pair_id: str, request: BlindPreferenceRequest):
        return self.store.add_blind_preference(pair_id, request)

    def calibrate(self, request: CalibrationRequestContract) -> CalibrationSummaryContract:
        manifest = self.store.manifest(request.benchmark_id, request.manifest_version)
        generations = self.store.generations(manifest.benchmark_id, manifest.version)
        judgments = self.store.judgments(manifest.benchmark_id, manifest.version)
        if any(item.evidence_origin == "fixture" for item in generations):
            return _blocked_calibration(
                "Fixture results validate calibration mechanics only; empirical calibration "
                "requires live execution records and actual human-reviewed references."
            )
        by_candidate = {item.candidate_id: item for item in generations if item.candidate_id}
        sample_by_id = {item.sample_id: item for item in manifest.samples}
        labels_by_subject: dict[str, set[str]] = defaultdict(set)
        scores_by_subject: dict[str, list[float]] = defaultdict(list)
        heldout_labels: dict[str, set[str]] = defaultdict(set)
        heldout_scores: dict[str, list[float]] = defaultdict(list)
        for judgment in judgments:
            generation = by_candidate.get(judgment.candidate_id)
            if generation is None or generation.identity_similarity is None:
                continue
            sample = sample_by_id[generation.sample_id]
            if judgment.identity_preservation == "uncertain":
                continue
            label = "preserved" if judgment.identity_preservation == "preserved" else "drift"
            if sample.partition == "calibration":
                labels_by_subject[generation.subject_group_id].add(label)
                scores_by_subject[generation.subject_group_id].append(
                    generation.identity_similarity
                )
            elif sample.partition == "held_out":
                heldout_labels[generation.subject_group_id].add(label)
                heldout_scores[generation.subject_group_id].append(
                    generation.identity_similarity
                )
        calibration = _one_score_per_subject(labels_by_subject, scores_by_subject)
        heldout = _one_score_per_subject(heldout_labels, heldout_scores)
        positives = sum(label == 1 for _, label in calibration)
        negatives = len(calibration) - positives
        if not calibration:
            return _blocked_calibration(
                "No reviewed calibration examples include usable facial embedding scores."
            )
        if (
            len(calibration) < _MIN_REVIEWED_SUBJECTS
            or positives < _MIN_PER_CLASS
            or negatives < _MIN_PER_CLASS
        ):
            return CalibrationSummaryContract(
                status="blocked",
                calibration_subjects=len(calibration),
                calibration_preserved_subjects=positives,
                calibration_drift_subjects=negatives,
                held_out_subjects=len(heldout),
                limitation=(
                    "Insufficient reviewed calibration data; require at least 20 subjects "
                    "and 5 examples in each identity class."
                ),
            )
        threshold = _select_identity_threshold(calibration)
        heldout_positive = sum(label == 1 for _, label in heldout)
        heldout_negative = len(heldout) - heldout_positive
        if (
            len(heldout) < _MIN_REVIEWED_SUBJECTS
            or heldout_positive < _MIN_PER_CLASS
            or heldout_negative < _MIN_PER_CLASS
        ):
            return CalibrationSummaryContract(
                status="blocked",
                threshold=threshold,
                calibration_subjects=len(calibration),
                calibration_preserved_subjects=positives,
                calibration_drift_subjects=negatives,
                held_out_subjects=len(heldout),
                limitation=(
                    "Threshold was selected on calibration examples only; held-out "
                    "performance remains blocked until at least 20 reviewed subjects "
                    "with 5 examples in each identity class are available."
                ),
            )
        heldout_predictions = [
            (score >= threshold, bool(label)) for score, label in heldout
        ]
        tp = sum(predicted and actual for predicted, actual in heldout_predictions)
        tn = sum(not predicted and not actual for predicted, actual in heldout_predictions)
        false_accepts = sum(predicted and not actual for predicted, actual in heldout_predictions)
        false_rejects = sum(not predicted and actual for predicted, actual in heldout_predictions)
        true_positive_values = [
            float(predicted) for predicted, actual in heldout_predictions if actual
        ]
        true_negative_values = [
            float(not predicted) for predicted, actual in heldout_predictions if not actual
        ]
        sensitivity_low, sensitivity_high = _mean_interval(true_positive_values)
        specificity_low, specificity_high = _mean_interval(true_negative_values)
        balanced = (tp / heldout_positive + tn / heldout_negative) / 2
        return CalibrationSummaryContract(
            status="empirical",
            threshold=threshold,
            calibration_subjects=len(calibration),
            calibration_preserved_subjects=positives,
            calibration_drift_subjects=negatives,
            held_out_subjects=len(heldout),
            held_out_balanced_accuracy=balanced,
            held_out_balanced_accuracy_interval_low=(
                max(0.0, (sensitivity_low + specificity_low) / 2)
                if sensitivity_low is not None and specificity_low is not None else None
            ),
            held_out_balanced_accuracy_interval_high=(
                min(1.0, (sensitivity_high + specificity_high) / 2)
                if sensitivity_high is not None and specificity_high is not None else None
            ),
            held_out_false_acceptance_rate=false_accepts / heldout_negative,
            held_out_false_rejection_rate=false_rejects / heldout_positive,
            limitation=(
                "Threshold performance is measured on reviewed held-out subjects; "
                "it is not promoted into runtime identity validation automatically."
            ),
        )

    def create_experiment(
        self, request: ExperimentCreateRequest
    ) -> ExperimentSummaryContract:
        manifest = self.store.manifest(request.benchmark_id, request.manifest_version)
        config_ids = {item.configuration_id for item in manifest.configurations}
        if (
            request.champion_configuration_id not in config_ids
            or request.challenger_configuration_id not in config_ids
        ):
            raise ValueError("experiment configurations must be pinned in the benchmark manifest")
        settings = self.engine.settings
        if (
            request.max_generations > settings.max_generations
            or request.max_inferences > settings.max_inferences
            or request.max_spend_usd > settings.max_spend_usd
        ):
            raise ValueError("experiment budget cannot exceed the configured runtime budget")
        return self.store.create_experiment(request)

    def evaluate_experiment(self, experiment_id: str) -> ExperimentSummaryContract:
        experiment = self.store.experiment(experiment_id)
        if experiment.state in {"rejected", "stopped", "promoted", "rolled_back"}:
            raise ValueError("experiment is not eligible for reevaluation")
        manifest = self.store.manifest(experiment.benchmark_id, experiment.manifest_version)
        generations = self.store.generations(experiment.benchmark_id, experiment.manifest_version)
        judgments = self.store.judgments(experiment.benchmark_id, experiment.manifest_version)
        sample_by_id = {item.sample_id: item for item in manifest.samples}
        label_by_candidate: dict[str, list[HumanEvaluationJudgmentContract]] = defaultdict(list)
        for judgment in judgments:
            label_by_candidate[judgment.candidate_id].append(judgment)
        candidate_states = self._candidate_states()
        paired_counts = {}
        criteria = []
        for partition in ("calibration", "held_out"):
            champion, challenger = _paired_values(
                generations, label_by_candidate, sample_by_id,
                experiment.champion_configuration_id,
                experiment.challenger_configuration_id,
                partition, candidate_states,
            )
            paired_counts[partition] = len(set(champion["identity"]) & set(challenger["identity"]))
        if (
            paired_counts["calibration"] < experiment.minimum_subjects
            or paired_counts["held_out"] < experiment.minimum_subjects
        ):
            return self.store.update_experiment(
                experiment_id,
                "insufficient_evidence",
                "Promotion blocked: paired reviewed calibration and held-out samples "
                f"require {experiment.minimum_subjects} subject groups.",
                criteria=[],
                paired_calibration_subjects=paired_counts["calibration"],
                paired_held_out_subjects=paired_counts["held_out"],
            )
        champion, challenger = _paired_values(
            generations, label_by_candidate, sample_by_id,
            experiment.champion_configuration_id,
            experiment.challenger_configuration_id,
            "held_out", candidate_states,
        )
        for name, hard_gate in (
            ("identity_preservation", "non_inferior"),
            ("authenticity", "non_inferior"),
            ("visual_quality", "improve"),
            ("instruction_adherence", "non_inferior"),
            ("provider_reliability", "non_inferior"),
            ("cost_per_accepted_image", "no_higher"),
        ):
            criterion = _compare_criterion(name, champion[name], challenger[name], hard_gate)
            criteria.append(criterion)
        fixture_only = any(
            item.evidence_origin == "fixture"
            and item.configuration_id in {
                experiment.champion_configuration_id,
                experiment.challenger_configuration_id,
            }
            for item in generations
        )
        if any(item.status == "insufficient_evidence" for item in criteria):
            return self.store.update_experiment(
                experiment_id, "insufficient_evidence",
                "Promotion blocked: one or more mandatory metrics lack reviewed evidence.",
                criteria=criteria,
                paired_calibration_subjects=paired_counts["calibration"],
                paired_held_out_subjects=paired_counts["held_out"],
            )
        if any(item.status == "fail" for item in criteria):
            return self.store.update_experiment(
                experiment_id, "rejected",
                "Challenger failed at least one predefined identity, authenticity, "
                "quality, adherence, reliability, or cost gate.",
                criteria=criteria,
                paired_calibration_subjects=paired_counts["calibration"],
                paired_held_out_subjects=paired_counts["held_out"],
            )
        if fixture_only:
            return self.store.update_experiment(
                experiment_id, "insufficient_evidence",
                "Fixture mechanics passed the predefined comparisons, but fixture data "
                "cannot support empirical promotion.",
                criteria=criteria,
                paired_calibration_subjects=paired_counts["calibration"],
                paired_held_out_subjects=paired_counts["held_out"],
            )
        return self.store.update_experiment(
            experiment_id, "awaiting_human_approval",
            "All predefined gates passed; explicit human approval is still required.",
            criteria=criteria,
            paired_calibration_subjects=paired_counts["calibration"],
            paired_held_out_subjects=paired_counts["held_out"],
        )

    def promote(
        self, experiment_id: str, request: ExperimentApprovalRequest
    ) -> PromotionEventContract:
        experiment = self.store.experiment(experiment_id)
        if experiment.state != "awaiting_human_approval":
            raise ValueError("experiment has not passed evidence gates for promotion")
        if any(item.status != "pass" for item in experiment.criteria):
            raise ValueError("promotion requires every predefined gate to pass")
        event = PromotionEventContract(
            event_id=str(uuid.uuid4()),
            experiment_id=experiment_id,
            action="promote",
            configuration_id=experiment.challenger_configuration_id,
            previous_configuration_id=experiment.champion_configuration_id,
            approved_by=request.approved_by,
            created_at=datetime.now(timezone.utc),
        )
        self.store.record_promotion(event)
        self.store.update_experiment(
            experiment_id, "promoted", "Human-approved local promotion recorded.",
            request.approved_by,
        )
        return event

    def rollback(
        self, experiment_id: str, request: ExperimentApprovalRequest
    ) -> PromotionEventContract:
        experiment = self.store.experiment(experiment_id)
        if experiment.state != "promoted":
            raise ValueError("only a promoted experiment can be rolled back")
        event = PromotionEventContract(
            event_id=str(uuid.uuid4()),
            experiment_id=experiment_id,
            action="rollback",
            configuration_id=experiment.champion_configuration_id,
            previous_configuration_id=experiment.challenger_configuration_id,
            approved_by=request.approved_by,
            created_at=datetime.now(timezone.utc),
        )
        self.store.record_promotion(event)
        self.store.update_experiment(
            experiment_id, "rolled_back", "Human-approved rollback to the prior champion recorded.",
            request.approved_by,
        )
        return event

    def dashboard(self) -> EvaluationDashboardContract:
        manifests = self.store.manifests()
        generations = self.store.generations()
        judgments = self.store.judgments()
        blind = self.store.blind_preference_results()
        candidates = self._candidate_states()
        latest = _latest_manifests(manifests)
        latest_keys = {
            (item.benchmark_id, item.version) for item in latest
        }
        partitions: dict[str, set[str]] = defaultdict(set)
        sample_partitions = {}
        sample_count = 0
        for manifest in latest:
            sample_count += len(manifest.samples)
            for sample in manifest.samples:
                partitions[sample.partition].add(sample.subject_group_id)
                sample_partitions[
                    (manifest.benchmark_id, manifest.version, sample.sample_id)
                ] = sample.partition
        current_generations = [
            item for item in generations
            if (item.benchmark_id, item.manifest_version) in latest_keys
        ]
        generation_by_candidate = {
            item.candidate_id: item
            for item in current_generations if item.candidate_id
        }
        reviewed: set[str] = set()
        reviewed_labels: dict[str, dict[str, set[str]]] = defaultdict(
            lambda: defaultdict(set)
        )
        for judgment in judgments:
            manifest_key = (judgment.benchmark_id, judgment.manifest_version)
            if manifest_key not in latest_keys:
                continue
            reviewed.add(judgment.subject_group_id)
            generation = generation_by_candidate.get(judgment.candidate_id)
            partition = sample_partitions.get((
                judgment.benchmark_id, judgment.manifest_version, judgment.sample_id
            ))
            if (
                generation
                and generation.identity_similarity is not None
                and judgment.identity_preservation != "uncertain"
                and partition in {"calibration", "held_out"}
            ):
                reviewed_labels[partition][judgment.subject_group_id].add(
                    judgment.identity_preservation
                )
        usable_reviewed = {
            partition: {
                subject: next(iter(labels))
                for subject, labels in values.items()
                if len(labels) == 1
            }
            for partition, values in reviewed_labels.items()
        }
        missing = []
        for partition, display in (
            ("calibration", "calibration"),
            ("held_out", "held-out"),
        ):
            labels = usable_reviewed.get(partition, {})
            if len(labels) < _MIN_REVIEWED_SUBJECTS:
                missing.append(f"20 reviewed {display} subject groups with usable embedding scores")
            preserved = sum(value == "preserved" for value in labels.values())
            drift = sum(value == "not_preserved" for value in labels.values())
            if preserved < _MIN_PER_CLASS or drift < _MIN_PER_CLASS:
                missing.append(
                    f"5 identity-preserved and 5 identity-drift {display} subject groups"
                )
        if not reviewed:
            missing.append("human identity/authenticity/quality/adherence judgments")
        if not any(item.identity_similarity is not None for item in current_generations):
            missing.append("facial embedding weights and similarity evidence")
        if not any(item.evidence_origin == "live" for item in current_generations):
            missing.append("live provider benchmark generations")
        if any(item.evidence_origin == "fixture" for item in generations):
            missing.append("live-only evidence; fixture records are provisional")
        sufficiency = "sufficient" if not missing else (
            "unavailable" if not manifests else "insufficient"
        )
        latest_manifest = max(manifests, key=lambda item: item.created_at) if manifests else None
        calibration = (
            self.calibrate(CalibrationRequestContract(
                benchmark_id=latest_manifest.benchmark_id,
                manifest_version=latest_manifest.version,
            ))
            if latest_manifest else _blocked_calibration("No benchmark manifest exists.")
        )
        metrics = _metrics(
            generations, judgments, blind, candidates, self.engine.store.list()
        )
        if any(item.evidence_origin == "fixture" for item in current_generations):
            for metric in metrics:
                if metric.status != "unavailable":
                    metric.status = "provisional"
                    metric.limitation = (
                        "Fixture-based correctness only; do not treat as empirical "
                        "quality evidence."
                    )
        provider_rows, execution_rows = self._operational_history()
        return EvaluationDashboardContract(
            coverage=EvaluationCoverageContract(
                manifests=len(manifests),
                samples=sample_count,
                development_subjects=len(partitions["development"]),
                calibration_subjects=len(partitions["calibration"]),
                held_out_subjects=len(partitions["held_out"]),
                independent_generations=sum(
                    item.independent_replicate for item in generations
                ),
                cached_executions=sum(item.cached_execution for item in generations),
                fixture_generations=sum(
                    item.evidence_origin == "fixture" for item in generations
                ),
                reviewed_subjects=len(reviewed),
                evidence_sufficiency=sufficiency,
                missing_evidence=missing,
            ),
            calibration=calibration,
            metrics=metrics,
            providers=provider_rows,
            executions=execution_rows,
            experiments=self.store.experiments(),
            promotion_history=self.store.promotion_history(),
            active_configuration_id=self.store.active_configuration(),
        )

    def _candidate_states(self) -> dict[str, str]:
        result = {}
        for run in self.optimizations.list_runs():
            for candidate in self.optimizations.candidates(run["run_id"]):
                result[candidate["candidate_id"]] = candidate["status"]
        return result

    def _operational_history(self):
        runs = self.engine.store.list()
        grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)
        history = []
        for row in runs:
            try:
                details = self.engine.store.get(row["execution_id"])
            except ValueError:
                details = {}
            status = row["status"]
            error = details.get("error_code")
            history.append(ExecutionHistoryContract(
                execution_id=row["execution_id"],
                status=status,
                operation=row["operation"],
                provider=row["provider"],
                requested_model=row["requested_model"],
                created_at=datetime.fromisoformat(row["created_at"]),
                task_count=row["task_count"] or 0,
                completed_count=row["completed_count"] or 0,
                error_code=error,
            ))
            grouped[(row["provider"], row["requested_model"])].append(row)
        summaries = []
        for (provider, model), items in sorted(grouped.items()):
            provenances = [
                provenance
                for row in items
                for provenance in self.engine.store.provenance(row["execution_id"])
            ]
            served = sorted({
                item["served_model"] for item in provenances if item.get("served_model")
            })
            costs = [
                Decimal(item["cost_usd"])
                for item in provenances if item.get("cost_usd") is not None
            ]
            latencies = [
                item["latency_ms"] for item in provenances
                if item.get("latency_ms") is not None
            ]
            inputs = [item["input_tokens"] for item in provenances if item.get("input_tokens") is not None]
            outputs = [item["output_tokens"] for item in provenances if item.get("output_tokens") is not None]
            failures = sum(item["status"] in {"failed", "interrupted"} for item in items)
            summaries.append(ProviderModelSummaryContract(
                provider=provider,
                requested_model=model,
                served_models=served,
                executions=len(items),
                failures=failures,
                reliability=(len(items) - failures) / len(items) if items else None,
                latency_ms_mean=mean(latencies) if latencies else None,
                input_tokens=sum(inputs) if inputs else None,
                output_tokens=sum(outputs) if outputs else None,
                cost_usd=sum(costs, Decimal("0")) if costs else None,
                evidence_status=(
                    "measured" if provenances and len(items) >= _MIN_REVIEWED_SUBJECTS
                    else "provisional" if provenances else "unavailable"
                ),
            ))
        return summaries, list(reversed(history[-100:]))


def _metrics(generations, judgments, blind, candidates, executions):
    gen_by_candidate = {
        item.candidate_id: item for item in generations if item.candidate_id
    }
    labels: dict[str, list[HumanEvaluationJudgmentContract]] = defaultdict(list)
    for item in judgments:
        labels[item.candidate_id].append(item)
    metrics = []

    embeddings = [
        (item.subject_group_id, item.identity_similarity)
        for item in generations if item.identity_similarity is not None
    ]
    metrics.append(_metric(
        "facial_embedding_similarity", embeddings, "similarity",
        "Mean local facial embedding similarity; denominator is generation records with a score.",
        denominator=len(embeddings), statistical_unit="subject_group",
    ))
    identity_labels = [
        (item.subject_group_id, 1.0 if label.identity_preservation == "preserved" else 0.0)
        for candidate_id, values in labels.items()
        for label in values if label.identity_preservation != "uncertain"
        for item in [gen_by_candidate[candidate_id]]
    ]
    metrics.append(_rate_metric(
        "human_identity_preservation", identity_labels,
        "Human-preserved labels / conclusive human identity labels.",
    ))
    rejection = [
        (item.subject_group_id, 1.0 if item.automated_identity_outcome == "not_preserved" else 0.0)
        for item in generations
        if item.automated_identity_outcome in {"preserved", "not_preserved"}
    ]
    metrics.append(_rate_metric(
        "identity_rejection_rate", rejection,
        "Automated identity rejections / generations with a conclusive automated identity decision.",
    ))
    artifact_labels = [
        (gen_by_candidate[candidate_id].subject_group_id, float(label.visual_artifact_present))
        for candidate_id, values in labels.items() for label in values
    ]
    metrics.append(_rate_metric(
        "visual_artifact_rate", artifact_labels,
        "Human labels with visible artifacts / all reviewed generations.",
    ))
    adherence = [
        (gen_by_candidate[candidate_id].subject_group_id, float(label.instruction_adherence == "pass"))
        for candidate_id, values in labels.items()
        for label in values if label.instruction_adherence != "uncertain"
    ]
    metrics.append(_rate_metric(
        "instruction_adherence", adherence,
        "Human pass labels / conclusive instruction-adherence labels.",
    ))
    preference_values = []
    for preference, candidate_left in blind:
        if preference.winner not in {"left", "right"}:
            continue
        candidate_won = (
            preference.winner == "left" if candidate_left
            else preference.winner == "right"
        )
        preference_values.append((preference.subject_group_id, float(candidate_won)))
    metrics.append(_rate_metric(
        "blind_enhancement_preference_rate", preference_values,
        "Blinded human candidate wins / decisive left-right human preferences; ties and uncertain judgments are excluded.",
    ))
    quality = [
        (gen_by_candidate[candidate_id].subject_group_id, float(label.visual_quality))
        for candidate_id, values in labels.items() for label in values
    ]
    quality_by_subject = _group_means(quality)
    quality_variance = variance(list(quality_by_subject.values())) if len(quality_by_subject) > 1 else None
    variance_low, variance_high = (
        _bootstrap_variance_interval(list(quality_by_subject.values()))
        if quality_variance is not None else (None, None)
    )
    metrics.append(MetricResultContract(
        name="output_quality_variance",
        value=quality_variance,
        status=_status(len(quality_by_subject), quality_variance is not None),
        unit="quality_score_squared",
        denominator=max(0, len(quality_by_subject) - 1),
        observations=len(quality),
        subjects=len(quality_by_subject),
        interval_low=variance_low,
        interval_high=variance_high,
        statistical_unit="subject_group",
        definition="Unbiased sample variance of per-subject mean human quality scores; variants are averaged within subject.",
        limitation=None if quality_variance is not None else "At least two reviewed subject groups are required.",
    ))
    reviewed_decisions = [
        item for item in generations
        if candidates.get(item.candidate_id) in {"accepted", "rejected"}
    ]
    metrics.append(_rate_metric(
        "accepted_generation_rate",
        [(item.subject_group_id, float(candidates.get(item.candidate_id) == "accepted"))
         for item in reviewed_decisions],
        "Human-accepted candidates / candidates with a final human accept or reject decision.",
    ))
    metrics.append(_agreement_metric(labels, gen_by_candidate))
    false_accepts = []
    false_rejects = []
    for candidate_id, values in labels.items():
        generation = gen_by_candidate[candidate_id]
        for label in values:
            if label.identity_preservation == "not_preserved" and generation.automated_identity_outcome in {"preserved", "not_preserved"}:
                false_accepts.append((
                    generation.subject_group_id,
                    float(generation.automated_identity_outcome == "preserved"),
                ))
            if label.identity_preservation == "preserved" and generation.automated_identity_outcome in {"preserved", "not_preserved"}:
                false_rejects.append((
                    generation.subject_group_id,
                    float(generation.automated_identity_outcome == "not_preserved"),
                ))
    metrics.append(_rate_metric(
        "false_acceptance_rate", false_accepts,
        "Automated-preserved outcomes / reviewed identity-drift examples.",
    ))
    metrics.append(_rate_metric(
        "false_rejection_rate", false_rejects,
        "Automated-rejected outcomes / reviewed identity-preserved examples.",
    ))
    accepted_gens = [
        item for item in generations
        if candidates.get(item.candidate_id) == "accepted"
        and item.cost_usd is not None and item.method == "generative"
    ]
    measured_cost = [
        item for item in accepted_gens if item.cost_status == "measured"
    ]
    estimated_cost = [
        item for item in accepted_gens if item.cost_status == "estimated"
    ]
    cost_items = measured_cost or estimated_cost
    cost_by_subject = _group_means([
        (item.subject_group_id, float(item.cost_usd)) for item in cost_items
    ])
    cost_low, cost_high = _mean_interval(list(cost_by_subject.values()))
    metrics.append(MetricResultContract(
        name="cost_per_accepted_image",
        value=(
            float(sum((item.cost_usd for item in cost_items), Decimal("0")) / len(cost_items))
            if cost_items else None
        ),
        status=(
            "measured" if measured_cost and len(cost_by_subject) >= _MIN_REVIEWED_SUBJECTS
            else "provisional" if measured_cost
            else "estimated" if estimated_cost else "unavailable"
        ),
        unit="USD_per_accepted_generation",
        numerator=float(sum((item.cost_usd for item in cost_items), Decimal("0"))) if cost_items else None,
        denominator=len(cost_items),
        observations=len(cost_items),
        subjects=len(cost_by_subject),
        interval_low=cost_low,
        interval_high=cost_high,
        statistical_unit="accepted_image",
        definition="Measured or estimated provider cost / human-accepted generative candidates with recorded cost.",
        limitation="Not applicable local deterministic edits and missing provider costs are excluded.",
    ))
    latency_items = [
        (item.subject_group_id, float(item.latency_ms))
        for item in generations if item.latency_ms is not None
    ]
    metrics.append(_metric(
        "execution_latency", latency_items, "milliseconds",
        "Mean P03 generation latency; denominator is generations with recorded provider latency.",
        denominator=len(latency_items), statistical_unit="subject_group",
    ))
    execution_rate = [
        (item.subject_group_id, float(item.execution_status == "completed"))
        for item in generations if item.method == "generative"
    ]
    metrics.append(_rate_metric(
        "provider_reliability", execution_rate,
        "Completed benchmark generation attempts / all recorded benchmark generation attempts.",
    ))
    served = [item for item in generations if item.served_model]
    drift = [
        (item.subject_group_id, float(item.served_model != item.requested_model))
        for item in served
    ]
    metrics.append(_rate_metric(
        "observed_model_drift", drift,
        "Served-model mismatches / generations with a reported served model; this detects routing changes, not quality drift.",
    ))
    return metrics


def _rate_metric(name, values, definition):
    denominator = len(values)
    numerator = sum(value for _, value in values)
    return _metric(
        name, values, "rate", definition,
        numerator=numerator, denominator=denominator,
        statistical_unit="subject_group",
        clamp=(0.0, 1.0),
    )


def _metric(
    name, values, unit, definition, *, numerator=None, denominator=None,
    statistical_unit: Literal[
        "subject_group", "generation", "accepted_image"
    ] = "subject_group",
    clamp=None,
):
    groups = _group_means(values)
    if not values:
        return MetricResultContract(
            name=name, value=None, status="unavailable", unit=unit,
            numerator=numerator, denominator=denominator or 0, observations=0,
            subjects=0, interval_low=None, interval_high=None,
            statistical_unit=statistical_unit, definition=definition,
            limitation="No qualifying evidence is recorded.",
        )
    value = mean(groups.values())
    low, high = _mean_interval(list(groups.values()))
    if clamp and low is not None and high is not None:
        low = max(clamp[0], low)
        high = min(clamp[1], high)
    return MetricResultContract(
        name=name, value=value, status=_status(len(groups), True), unit=unit,
        numerator=numerator, denominator=denominator if denominator is not None else len(values),
        observations=len(values), subjects=len(groups), interval_low=low,
        interval_high=high, statistical_unit=statistical_unit,
        definition=definition,
        limitation=(
            None if len(groups) >= _MIN_REVIEWED_SUBJECTS
            else "Provisional: fewer than 20 independent subject groups."
        ),
    )


def _agreement_metric(labels, generations):
    values_by_subject: dict[str, list[float]] = defaultdict(list)
    comparisons = 0
    agreements = 0
    for candidate_id, items in labels.items():
        generation = generations[candidate_id]
        for index, first in enumerate(items):
            for second in items[index + 1:]:
                pairs = (
                    first.identity_preservation == second.identity_preservation,
                    first.authenticity == second.authenticity,
                    first.visual_quality == second.visual_quality,
                    first.instruction_adherence == second.instruction_adherence,
                )
                values_by_subject[generation.subject_group_id].append(
                    sum(pairs) / len(pairs)
                )
                comparisons += len(pairs)
                agreements += sum(pairs)
    per_subject = [
        (subject, mean(values)) for subject, values in values_by_subject.items()
    ]
    metric = _metric(
        "inter_evaluator_agreement", per_subject, "proportion",
        "Mean exact agreement across independent reviewer pairs and four label dimensions, averaged per subject; this is observed agreement, not chance-corrected kappa.",
        numerator=agreements, denominator=comparisons,
        statistical_unit="subject_group", clamp=(0.0, 1.0),
    )
    metric.observations = comparisons
    return metric


def _group_means(values):
    grouped: dict[str, list[float]] = defaultdict(list)
    for subject, value in values:
        grouped[subject].append(float(value))
    return {subject: mean(items) for subject, items in grouped.items()}


def _mean_interval(values):
    if len(values) < 2:
        return None, None
    average = mean(values)
    margin = 1.96 * math.sqrt(variance(values) / len(values))
    return average - margin, average + margin


def _bootstrap_variance_interval(values):
    seed = int(hashlib.sha256(
        json.dumps(sorted(values), separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16], 16)
    generator = random.Random(seed)
    size = len(values)
    estimates = sorted(
        variance([values[generator.randrange(size)] for _ in range(size)])
        for _ in range(1000)
    )
    return estimates[24], estimates[974]


def _status(subjects, has_value):
    if not has_value:
        return "unavailable"
    return "measured" if subjects >= _MIN_REVIEWED_SUBJECTS else "provisional"


def _blocked_calibration(limitation):
    return CalibrationSummaryContract(
        status="unavailable" if "No benchmark" in limitation else "blocked",
        calibration_subjects=0,
        calibration_preserved_subjects=0,
        calibration_drift_subjects=0,
        held_out_subjects=0,
        limitation=limitation,
    )


def _one_score_per_subject(labels, scores):
    result = []
    for subject, classes in labels.items():
        if len(classes) != 1 or not scores.get(subject):
            continue
        result.append((mean(scores[subject]), int(next(iter(classes)) == "preserved")))
    return result


def _select_identity_threshold(values):
    scores = sorted({score for score, _ in values})
    candidates = [0.0]
    candidates.extend((left + right) / 2 for left, right in zip(scores, scores[1:]))
    candidates.append(min(1.0, max(scores)))
    best = (-1.0, -1.0)
    threshold = candidates[0]
    for candidate in candidates:
        positive = [label for _, label in values if label]
        negative = [label for _, label in values if not label]
        true_positive = sum(score >= candidate and label for score, label in values)
        true_negative = sum(score < candidate and not label for score, label in values)
        balanced = (
            true_positive / len(positive) + true_negative / len(negative)
        ) / 2
        # Higher thresholds win exact ties to favor fail-closed identity rejection.
        score = (balanced, candidate)
        if score > best:
            best, threshold = score, candidate
    return threshold


def _latest_manifests(manifests):
    latest = {}
    for manifest in manifests:
        if manifest.benchmark_id not in latest or manifest.version > latest[manifest.benchmark_id].version:
            latest[manifest.benchmark_id] = manifest
    return list(latest.values())


def _find_configuration(manifest, configuration_id):
    config = next(
        (item for item in manifest.configurations if item.configuration_id == configuration_id),
        None,
    )
    if config is None:
        raise ValueError("configuration is not present in the benchmark manifest")
    return config


def _expected_benchmark_prompt(instructions, scope):
    from .prompts import render_prompt

    return render_prompt(
        "P03", instructions=instructions, scope=scope, variant="benchmark-replicate"
    )


def _paired_values(
    generations, labels_by_candidate, sample_by_id,
    champion_id, challenger_id, partition, candidate_states,
):
    values = {
        "identity": defaultdict(list),
        "authenticity": defaultdict(list),
        "visual_quality": defaultdict(list),
        "instruction_adherence": defaultdict(list),
        "provider_reliability": defaultdict(list),
        "cost_per_accepted_image": defaultdict(list),
    }
    candidate_ids = defaultdict(list)
    for generation in generations:
        sample = sample_by_id[generation.sample_id]
        if sample.partition != partition:
            continue
        values["provider_reliability"][
            generation.configuration_id, generation.subject_group_id
        ].append(float(generation.execution_status == "completed"))
        if (
            generation.candidate_id
            and candidate_states.get(generation.candidate_id) == "accepted"
            and generation.cost_usd is not None
            and generation.cost_status in {"measured", "estimated"}
        ):
            values["cost_per_accepted_image"][
                generation.configuration_id, generation.subject_group_id
            ].append(float(generation.cost_usd))
        if generation.candidate_id:
            candidate_ids[
                generation.configuration_id, generation.subject_group_id
            ].append(generation.candidate_id)
        for label in labels_by_candidate.get(generation.candidate_id, []):
            config = generation.configuration_id
            if label.identity_preservation != "uncertain":
                values["identity"][config, generation.subject_group_id].append(
                    float(label.identity_preservation == "preserved")
                )
            if label.authenticity != "uncertain":
                values["authenticity"][config, generation.subject_group_id].append(
                    float(label.authenticity == "authentic")
                )
            values["visual_quality"][config, generation.subject_group_id].append(
                float(label.visual_quality)
            )
            if label.instruction_adherence != "uncertain":
                values["instruction_adherence"][config, generation.subject_group_id].append(
                    float(label.instruction_adherence == "pass")
                )

    result = {}
    for configuration_id in (champion_id, challenger_id):
        result[configuration_id] = {}
        for metric in values:
            result[configuration_id][metric] = {
                subject: mean(observations)
                for (config, subject), observations in values[metric].items()
                if config == configuration_id and observations
            }
    return result[champion_id], result[challenger_id]


def _compare_criterion(name, champion_map, challenger_map, rule):
    paired = sorted(set(champion_map) & set(challenger_map))
    if len(paired) < _MIN_REVIEWED_SUBJECTS:
        return ExperimentCriterionContract(
            name=name, status="insufficient_evidence",
            definition=f"Requires at least {_MIN_REVIEWED_SUBJECTS} paired held-out subject groups.",
        )
    differences = [
        challenger_map[subject] - champion_map[subject] for subject in paired
    ]
    delta = mean(differences)
    low, high = _mean_interval(differences)
    if rule == "improve":
        passed = low is not None and low > 0
    elif rule == "non_inferior":
        passed = low is not None and low >= 0
    else:
        passed = delta <= 0 and high is not None and high <= 0
    return ExperimentCriterionContract(
        name=name,
        champion_value=mean(champion_map[subject] for subject in paired),
        challenger_value=mean(challenger_map[subject] for subject in paired),
        difference=delta,
        interval_low=low,
        interval_high=high,
        status="pass" if passed else "fail",
        definition=(
            "Paired held-out subject-level comparison; intervals use a normal "
            "approximation over independent subject groups."
        ),
    )
