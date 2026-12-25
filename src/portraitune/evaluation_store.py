"""Private immutable benchmark and evaluation evidence persistence."""

import hashlib
import json
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from .contracts.evaluation import (
    BenchmarkManifestContract,
    BenchmarkManifestCreateRequest,
    BlindPreferenceContract,
    BlindReviewTaskContract,
    ExperimentCreateRequest,
    ExperimentSummaryContract,
    GenerationObservationContract,
    HumanEvaluationJudgmentContract,
    HumanEvaluationJudgmentRequest,
    PromotionEventContract,
)
from .database import Database


class EvidenceConflict(ValueError):
    """Evidence conflicts with an immutable or already-recorded observation."""


class EvaluationStore:
    def __init__(self, database: Database):
        self.database = database

    def create_manifest(
        self, request: BenchmarkManifestCreateRequest
    ) -> BenchmarkManifestContract:
        body = request.model_dump(mode="json", exclude={"schema_version"})
        encoded = json.dumps(body, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        now = _now()
        manifest = BenchmarkManifestContract(
            **request.model_dump(mode="python"),
            created_at=now,
            content_sha256=digest,
        )
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """SELECT content_sha256,manifest_json FROM benchmark_manifests
                   WHERE benchmark_id=? AND version=?""",
                (manifest.benchmark_id, manifest.version),
            ).fetchone()
            if existing:
                if existing["content_sha256"] == digest:
                    return BenchmarkManifestContract.model_validate_json(
                        existing["manifest_json"]
                    )
                raise EvidenceConflict("benchmark manifest versions are immutable")
            prior = connection.execute(
                """SELECT manifest_json FROM benchmark_manifests
                   WHERE benchmark_id=? ORDER BY version""",
                (manifest.benchmark_id,),
            ).fetchall()
            all_manifests = connection.execute(
                "SELECT manifest_json FROM benchmark_manifests"
            ).fetchall()
            expected_version = len(prior) + 1
            if manifest.version != expected_version:
                raise ValueError(f"next immutable manifest version must be {expected_version}")
            old_subject_partitions: dict[str, str] = {}
            old_hash_partitions: dict[str, str] = {}
            for row in all_manifests:
                previous = BenchmarkManifestContract.model_validate_json(
                    row["manifest_json"]
                )
                for sample in previous.samples:
                    old_subject_partitions[sample.subject_group_id] = sample.partition
                    old_hash_partitions[sample.original_sha256] = sample.partition
            for sample in manifest.samples:
                if (
                    sample.subject_group_id in old_subject_partitions
                    and old_subject_partitions[sample.subject_group_id] != sample.partition
                ):
                    raise ValueError("a subject group cannot move between benchmark partitions")
                if (
                    sample.original_sha256 in old_hash_partitions
                    and old_hash_partitions[sample.original_sha256] != sample.partition
                ):
                    raise ValueError("a photograph cannot move between benchmark partitions")
            connection.execute(
                """INSERT INTO benchmark_manifests
                   (benchmark_id,version,content_sha256,manifest_json,created_at)
                   VALUES (?,?,?,?,?)""",
                (
                    manifest.benchmark_id, manifest.version, digest,
                    manifest.model_dump_json(), now.isoformat(),
                ),
            )
            connection.commit()
        return manifest

    def manifest(self, benchmark_id: str, version: int) -> BenchmarkManifestContract:
        with self.database.connect() as connection:
            row = connection.execute(
                """SELECT manifest_json FROM benchmark_manifests
                   WHERE benchmark_id=? AND version=?""",
                (benchmark_id, version),
            ).fetchone()
        if row is None:
            raise ValueError("benchmark manifest not found")
        return BenchmarkManifestContract.model_validate_json(row["manifest_json"])

    def manifests(self) -> list[BenchmarkManifestContract]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT manifest_json FROM benchmark_manifests ORDER BY benchmark_id,version"
            ).fetchall()
        return [
            BenchmarkManifestContract.model_validate_json(row["manifest_json"])
            for row in rows
        ]

    def next_replicate_index(
        self, benchmark_id: str, version: int, sample_id: str, configuration_id: str
    ) -> int:
        with self.database.connect() as connection:
            row = connection.execute(
                """SELECT COALESCE(MAX(replicate_index),0)+1 AS next_index
                   FROM evaluation_generations
                   WHERE benchmark_id=? AND manifest_version=? AND sample_id=?
                     AND configuration_id=?""",
                (benchmark_id, version, sample_id, configuration_id),
            ).fetchone()
        return int(row["next_index"])

    def record_generation(
        self, observation: GenerationObservationContract
    ) -> GenerationObservationContract:
        manifest = self.manifest(observation.benchmark_id, observation.manifest_version)
        sample = next(
            (item for item in manifest.samples if item.sample_id == observation.sample_id),
            None,
        )
        if (
            sample is None
            or sample.subject_group_id != observation.subject_group_id
            or observation.configuration_id not in {
                item.configuration_id for item in manifest.configurations
            }
        ):
            raise ValueError("generation does not match its immutable manifest sample")
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    """INSERT INTO evaluation_generations
                       (generation_id,benchmark_id,manifest_version,sample_id,
                        subject_group_id,configuration_id,candidate_id,output_artifact_id,
                        execution_id,replicate_index,independent_replicate,cached_execution,
                        observation_json,created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        observation.generation_id, observation.benchmark_id,
                        observation.manifest_version, observation.sample_id,
                        observation.subject_group_id, observation.configuration_id,
                        observation.candidate_id, observation.output_artifact_id,
                        observation.execution_id, observation.replicate_index,
                        int(observation.independent_replicate),
                        int(observation.cached_execution), observation.model_dump_json(),
                        observation.created_at.isoformat(),
                    ),
                )
                connection.commit()
            except sqlite3.IntegrityError:
                connection.rollback()
                raise EvidenceConflict("generation evidence was already recorded") from None
            except Exception:
                connection.rollback()
                raise
        return observation

    def generations(
        self, benchmark_id: str | None = None, version: int | None = None
    ) -> list[GenerationObservationContract]:
        clauses = []
        values: list[object] = []
        if benchmark_id is not None:
            clauses.append("benchmark_id=?")
            values.append(benchmark_id)
        if version is not None:
            clauses.append("manifest_version=?")
            values.append(version)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT observation_json FROM evaluation_generations"
                + where
                + " ORDER BY created_at,generation_id",
                values,
            ).fetchall()
        return [
            GenerationObservationContract.model_validate_json(row["observation_json"])
            for row in rows
        ]

    def generation_for_candidate(
        self, candidate_id: str
    ) -> GenerationObservationContract:
        with self.database.connect() as connection:
            row = connection.execute(
                """SELECT observation_json FROM evaluation_generations
                   WHERE candidate_id=? ORDER BY created_at DESC LIMIT 1""",
                (candidate_id,),
            ).fetchone()
        if row is None:
            raise ValueError("candidate is not registered in a benchmark")
        return GenerationObservationContract.model_validate_json(row["observation_json"])

    def add_judgment(
        self,
        generation: GenerationObservationContract,
        request: HumanEvaluationJudgmentRequest,
        manifest: BenchmarkManifestContract,
    ) -> HumanEvaluationJudgmentContract:
        judgment = HumanEvaluationJudgmentContract(
            **request.model_dump(mode="python"),
            judgment_id=str(uuid.uuid4()),
            benchmark_id=generation.benchmark_id,
            manifest_version=generation.manifest_version,
            sample_id=generation.sample_id,
            subject_group_id=generation.subject_group_id,
            reference_provenance_sha256=manifest.content_sha256,
            reviewed_at=_now(),
        )
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """SELECT judgment_json FROM evaluation_judgments
                   WHERE generation_id=? AND reviewer_id=?""",
                (generation.generation_id, request.reviewer_id),
            ).fetchone()
            if existing:
                raise EvidenceConflict("reviewer has already labeled this generation")
            connection.execute(
                """INSERT INTO evaluation_judgments
                   (judgment_id,generation_id,reviewer_id,judgment_json,reviewed_at)
                   VALUES (?,?,?,?,?)""",
                (
                    judgment.judgment_id, generation.generation_id,
                    request.reviewer_id, judgment.model_dump_json(),
                    judgment.reviewed_at.isoformat(),
                ),
            )
            connection.commit()
        return judgment

    def judgments(
        self, benchmark_id: str | None = None, version: int | None = None
    ) -> list[HumanEvaluationJudgmentContract]:
        clauses = []
        values: list[object] = []
        if benchmark_id is not None:
            clauses.append("g.benchmark_id=?")
            values.append(benchmark_id)
        if version is not None:
            clauses.append("g.manifest_version=?")
            values.append(version)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.database.connect() as connection:
            rows = connection.execute(
                """SELECT j.judgment_json FROM evaluation_judgments j
                   JOIN evaluation_generations g USING(generation_id)"""
                + where
                + " ORDER BY j.reviewed_at,j.judgment_id",
                values,
            ).fetchall()
        return [
            HumanEvaluationJudgmentContract.model_validate_json(row["judgment_json"])
            for row in rows
        ]

    def create_blind_pair(
        self,
        generation: GenerationObservationContract,
        original_artifact_id: str,
        reviewer_id: str,
        *,
        random_bytes=secrets.token_urlsafe,
        random_side=secrets.randbelow,
    ) -> BlindReviewTaskContract:
        pair_id = random_bytes(24)
        candidate_on_left = bool(random_side(2))
        left = (
            generation.output_artifact_id if candidate_on_left else original_artifact_id
        )
        right = original_artifact_id if candidate_on_left else generation.output_artifact_id
        now = datetime.now(timezone.utc)
        expires = now + timedelta(hours=4)
        with self.database.connect() as connection:
            completed = connection.execute(
                """SELECT 1 FROM blind_preference_judgments
                   WHERE generation_id=? AND reviewer_id=?""",
                (generation.generation_id, reviewer_id),
            ).fetchone()
            if completed:
                raise EvidenceConflict("reviewer has already rated this candidate blindly")
            connection.execute(
                """INSERT INTO blind_review_pairs
                   (pair_id,generation_id,left_artifact_id,right_artifact_id,
                     candidate_on_left,reviewer_id,expires_at,created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    pair_id, generation.generation_id, left, right,
                    int(candidate_on_left), reviewer_id,
                    expires.isoformat(), now.isoformat(),
                ),
            )
        return BlindReviewTaskContract(
            pair_id=pair_id,
            left_image_url=f"/api/v1/evaluation/blind-pairs/{pair_id}/images/left",
            right_image_url=f"/api/v1/evaluation/blind-pairs/{pair_id}/images/right",
            expires_at=expires,
        )

    def blind_image(self, pair_id: str, side: str) -> tuple[str, str]:
        if side not in {"left", "right"}:
            raise ValueError("blind comparison side is invalid")
        with self.database.connect() as connection:
            row = connection.execute(
                """SELECT left_artifact_id,right_artifact_id,expires_at
                   FROM blind_review_pairs WHERE pair_id=?""",
                (pair_id,),
            ).fetchone()
        if row is None or datetime.fromisoformat(row["expires_at"]) <= datetime.now(timezone.utc):
            raise ValueError("blind review task not found or expired")
        return row[f"{side}_artifact_id"], row["expires_at"]

    def add_blind_preference(
        self, pair_id: str, request
    ) -> BlindPreferenceContract:
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """SELECT p.generation_id,p.reviewer_id FROM blind_review_pairs p
                   WHERE p.pair_id=? AND p.expires_at>?""",
                (pair_id, _now().isoformat()),
            ).fetchone()
            if row is None:
                raise ValueError("blind review task not found or expired")
            if row["reviewer_id"] != request.reviewer_id:
                raise EvidenceConflict("blind review task belongs to another reviewer")
            gen_row = connection.execute(
                """SELECT observation_json FROM evaluation_generations
                   WHERE generation_id=?""",
                (row["generation_id"],),
            ).fetchone()
            generation = GenerationObservationContract.model_validate_json(
                gen_row["observation_json"]
            )
            preference = BlindPreferenceContract(
                **request.model_dump(mode="python"),
                pair_id=pair_id,
                benchmark_id=generation.benchmark_id,
                manifest_version=generation.manifest_version,
                sample_id=generation.sample_id,
                subject_group_id=generation.subject_group_id,
                reviewed_at=datetime.now(timezone.utc),
            )
            try:
                connection.execute(
                    """INSERT INTO blind_preference_judgments
                       (pair_id,generation_id,reviewer_id,winner,judgment_json,reviewed_at)
                       VALUES (?,?,?,?,?,?)""",
                    (
                        pair_id, generation.generation_id, request.reviewer_id, request.winner,
                        preference.model_dump_json(), preference.reviewed_at.isoformat(),
                    ),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise EvidenceConflict("reviewer has already labeled this blind pair") from None
        return preference

    def blind_preferences(self) -> list[BlindPreferenceContract]:
        with self.database.connect() as connection:
            rows = connection.execute(
                """SELECT judgment_json FROM blind_preference_judgments
                   ORDER BY reviewed_at,pair_id"""
            ).fetchall()
        return [
            BlindPreferenceContract.model_validate_json(row["judgment_json"])
            for row in rows
        ]

    def review_status(self, reviewer_id: str) -> tuple[list[str], list[str]]:
        with self.database.connect() as connection:
            human_rows = connection.execute(
                """SELECT DISTINCT g.candidate_id FROM evaluation_judgments j
                   JOIN evaluation_generations g USING(generation_id)
                   WHERE j.reviewer_id=? AND g.candidate_id IS NOT NULL
                   ORDER BY g.candidate_id""",
                (reviewer_id,),
            ).fetchall()
            blind_rows = connection.execute(
                """SELECT DISTINCT g.candidate_id
                   FROM blind_preference_judgments j
                   JOIN evaluation_generations g USING(generation_id)
                   WHERE j.reviewer_id=? AND g.candidate_id IS NOT NULL
                   ORDER BY g.candidate_id""",
                (reviewer_id,),
            ).fetchall()
        return (
            [row["candidate_id"] for row in human_rows],
            [row["candidate_id"] for row in blind_rows],
        )

    def blind_preference_results(self) -> list[tuple[BlindPreferenceContract, bool]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                """SELECT j.judgment_json,p.candidate_on_left
                   FROM blind_preference_judgments j
                   JOIN blind_review_pairs p USING(pair_id)
                   ORDER BY j.reviewed_at,j.pair_id"""
            ).fetchall()
        return [
            (
                BlindPreferenceContract.model_validate_json(row["judgment_json"]),
                bool(row["candidate_on_left"]),
            )
            for row in rows
        ]

    def create_experiment(self, request: ExperimentCreateRequest) -> ExperimentSummaryContract:
        now = _now()
        experiment = ExperimentSummaryContract(
            **request.model_dump(mode="python"),
            state="planned",
            reason="Awaiting paired benchmark evidence",
            created_at=now,
            updated_at=now,
        )
        with self.database.connect() as connection:
            connection.execute(
                """INSERT INTO evaluation_experiments
                   (experiment_id,benchmark_id,manifest_version,state,reason,
                    experiment_json,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    experiment.experiment_id, experiment.benchmark_id,
                    experiment.manifest_version, experiment.state, experiment.reason,
                    experiment.model_dump_json(), now.isoformat(), now.isoformat(),
                ),
            )
        return experiment

    def experiment(self, experiment_id: str) -> ExperimentSummaryContract:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT experiment_json FROM evaluation_experiments WHERE experiment_id=?",
                (experiment_id,),
            ).fetchone()
        if row is None:
            raise ValueError("experiment not found")
        return ExperimentSummaryContract.model_validate_json(row["experiment_json"])

    def experiments(self) -> list[ExperimentSummaryContract]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT experiment_json FROM evaluation_experiments ORDER BY created_at"
            ).fetchall()
        return [
            ExperimentSummaryContract.model_validate_json(row["experiment_json"])
            for row in rows
        ]

    def update_experiment(
        self,
        experiment_id: str,
        state: str,
        reason: str,
        approved_by: str | None = None,
        *,
        criteria=None,
        paired_calibration_subjects: int | None = None,
        paired_held_out_subjects: int | None = None,
    ) -> ExperimentSummaryContract:
        current = self.experiment(experiment_id)
        updated = ExperimentSummaryContract.model_validate({
            **current.model_dump(mode="json"),
            "state": state,
            "reason": reason[:300],
            "approved_by": approved_by or current.approved_by,
            "criteria": (
                [item.model_dump(mode="json") for item in criteria]
                if criteria is not None
                else [item.model_dump(mode="json") for item in current.criteria]
            ),
            "paired_calibration_subjects": (
                paired_calibration_subjects
                if paired_calibration_subjects is not None
                else current.paired_calibration_subjects
            ),
            "paired_held_out_subjects": (
                paired_held_out_subjects
                if paired_held_out_subjects is not None
                else current.paired_held_out_subjects
            ),
            "updated_at": _now().isoformat(),
        })
        with self.database.connect() as connection:
            connection.execute(
                """UPDATE evaluation_experiments SET state=?,reason=?,experiment_json=?,
                   approved_by=?,updated_at=? WHERE experiment_id=?""",
                (
                    updated.state, updated.reason, updated.model_dump_json(),
                    updated.approved_by, updated.updated_at.isoformat(), experiment_id,
                ),
            )
        return updated

    def reserve_experiment_run(
        self,
        experiment_id: str,
        run_id: str,
        generations: int,
        inferences: int,
        spend_usd: Decimal,
    ) -> None:
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT experiment_json FROM evaluation_experiments WHERE experiment_id=?",
                (experiment_id,),
            ).fetchone()
            if row is None:
                raise ValueError("experiment not found")
            experiment = ExperimentSummaryContract.model_validate_json(
                row["experiment_json"]
            )
            if experiment.state in {"rejected", "stopped", "promoted", "rolled_back"}:
                connection.rollback()
                raise ValueError("experiment is no longer accepting benchmark runs")
            used = connection.execute(
                """SELECT generations_reserved,inferences_reserved,spend_reserved_usd
                   FROM evaluation_experiment_runs WHERE experiment_id=?""",
                (experiment_id,),
            ).fetchall()
            used_generations = sum(item["generations_reserved"] for item in used)
            used_inferences = sum(item["inferences_reserved"] for item in used)
            used_spend = sum(
                (Decimal(item["spend_reserved_usd"]) for item in used),
                Decimal("0"),
            )
            if (
                used_generations + generations > experiment.max_generations
                or used_inferences + inferences > experiment.max_inferences
                or used_spend + spend_usd > experiment.max_spend_usd
            ):
                connection.rollback()
                raise ValueError("experiment budget would be exceeded")
            connection.execute(
                """INSERT INTO evaluation_experiment_runs
                   (experiment_id,run_id,generations_reserved,inferences_reserved,
                    spend_reserved_usd,created_at) VALUES (?,?,?,?,?,?)""",
                (
                    experiment_id, run_id, generations, inferences,
                    str(spend_usd), _now().isoformat(),
                ),
            )
            connection.execute(
                """UPDATE evaluation_experiments SET state='running',
                   reason='Bounded benchmark run reserved',updated_at=? WHERE experiment_id=?""",
                (_now().isoformat(), experiment_id),
            )
            connection.commit()

    def experiment_run_budget(self, run_id: str) -> tuple[int, int, Decimal] | None:
        with self.database.connect() as connection:
            row = connection.execute(
                """SELECT generations_reserved,inferences_reserved,spend_reserved_usd
                   FROM evaluation_experiment_runs WHERE run_id=?""",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        return (
            int(row["generations_reserved"]),
            int(row["inferences_reserved"]),
            Decimal(row["spend_reserved_usd"]),
        )

    def record_promotion(self, event: PromotionEventContract) -> None:
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if event.action == "promote":
                current = connection.execute(
                    "SELECT active_configuration_id FROM evaluation_runtime_state WHERE singleton_id=1"
                ).fetchone()["active_configuration_id"]
                if current is not None and current != event.previous_configuration_id:
                    raise EvidenceConflict("active configuration changed before promotion")
                connection.execute(
                    """UPDATE evaluation_runtime_state SET active_configuration_id=?
                       WHERE singleton_id=1""",
                    (event.configuration_id,),
                )
            else:
                current = connection.execute(
                    "SELECT active_configuration_id FROM evaluation_runtime_state WHERE singleton_id=1"
                ).fetchone()["active_configuration_id"]
                if current != event.previous_configuration_id:
                    raise EvidenceConflict("rollback target is not the active configuration")
                connection.execute(
                    """UPDATE evaluation_runtime_state SET active_configuration_id=?
                       WHERE singleton_id=1""",
                    (event.configuration_id,),
                )
            connection.execute(
                """INSERT INTO promotion_history
                   (event_id,experiment_id,action,configuration_id,
                    previous_configuration_id,approved_by,created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (
                    event.event_id, event.experiment_id, event.action,
                    event.configuration_id, event.previous_configuration_id,
                    event.approved_by, event.created_at.isoformat(),
                ),
            )
            connection.commit()

    def promotion_history(self) -> list[PromotionEventContract]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM promotion_history ORDER BY created_at,event_id"
            ).fetchall()
        return [
            PromotionEventContract(
                event_id=row["event_id"], experiment_id=row["experiment_id"],
                action=row["action"], configuration_id=row["configuration_id"],
                previous_configuration_id=row["previous_configuration_id"],
                approved_by=row["approved_by"],
                created_at=datetime.fromisoformat(row["created_at"]),
            )
            for row in rows
        ]

    def active_configuration(self) -> str | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT active_configuration_id FROM evaluation_runtime_state WHERE singleton_id=1"
            ).fetchone()
        return row["active_configuration_id"]


def _now() -> datetime:
    return datetime.now(timezone.utc)
