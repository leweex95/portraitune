"""Private persistent optimization runs, candidates, reviews, and portfolios."""

import json
import uuid
from datetime import datetime, timezone

from pydantic import ValidationError

from .contracts.optimization import (
    CandidateContract,
    OptimizationRequestContract,
    OptimizationStatus,
    PortfolioItemContract,
)
from .database import Database


class OptimizationBusy(RuntimeError):
    pass


class OptimizationStore:
    def __init__(self, database: Database):
        self.database = database

    def create_run(self, request: OptimizationRequestContract) -> str:
        run_id = str(uuid.uuid4())
        now = _now()
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            active = connection.execute(
                """SELECT 1 FROM optimization_runs
                   WHERE state NOT IN ('completed','rejected','manual_review','failed','interrupted')
                   LIMIT 1"""
            ).fetchone()
            if active:
                raise OptimizationBusy("an optimization is already active")
            connection.execute(
                """INSERT INTO optimization_runs
                   (run_id,state,request_json,progress,created_at,updated_at)
                   VALUES (?,'queued',?,'Queued',?,?)""",
                (run_id, request.model_dump_json(), now, now),
            )
            connection.commit()
        return run_id

    def set_state(
        self, run_id: str, state: str, progress: str, error_code: str | None = None
    ) -> None:
        now = _now()
        finished = now if state in {
            "completed", "rejected", "manual_review", "failed", "interrupted"
        } else None
        with self.database.connect() as connection:
            cursor = connection.execute(
                """UPDATE optimization_runs SET state=?,progress=?,error_code=?,
                   updated_at=?,finished_at=COALESCE(?,finished_at) WHERE run_id=?""",
                (state, progress[:400], error_code, now, finished, run_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("optimization run not found")

    def get_run(self, run_id: str) -> dict:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM optimization_runs WHERE run_id=?", (run_id,)
            ).fetchone()
        if row is None:
            raise ValueError("optimization run not found")
        status = OptimizationStatus(
            run_id=row["run_id"],
            state=row["state"],
            progress=row["progress"],
            error_code=row["error_code"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
        return {
            **status.model_dump(mode="json"),
            "request": json.loads(row["request_json"]),
            "report": json.loads(row["report_json"]),
            "candidates": self.candidates(run_id),
            "portfolio": self.portfolio(run_id),
        }

    def list_runs(self) -> list[dict]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT run_id,state,progress,error_code,created_at,updated_at "
                "FROM optimization_runs ORDER BY created_at DESC"
            ).fetchall()
        return [
            OptimizationStatus(
                run_id=row["run_id"], state=row["state"], progress=row["progress"],
                error_code=row["error_code"], created_at=row["created_at"],
                updated_at=row["updated_at"],
            ).model_dump(mode="json")
            for row in rows
        ]

    def update_report(self, run_id: str, values: dict) -> None:
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT report_json FROM optimization_runs WHERE run_id=?", (run_id,)
            ).fetchone()
            if row is None:
                raise ValueError("optimization run not found")
            report = json.loads(row["report_json"])
            report.update(values)
            connection.execute(
                "UPDATE optimization_runs SET report_json=?,updated_at=? WHERE run_id=?",
                (json.dumps(report, separators=(",", ":"), sort_keys=True), _now(), run_id),
            )
            connection.commit()

    def save_candidate(self, candidate: CandidateContract) -> None:
        with self.database.connect() as connection:
            connection.execute(
                """INSERT INTO optimization_candidates
                   (candidate_id,run_id,source_artifact_id,artifact_id,candidate_json,created_at)
                   VALUES (?,?,?,?,?,?)""",
                (
                    candidate.candidate_id, candidate.run_id, candidate.source_artifact_id,
                    candidate.artifact_id, candidate.model_dump_json(), _now(),
                ),
            )

    def candidates(self, run_id: str) -> list[dict]:
        with self.database.connect() as connection:
            rows = connection.execute(
                """SELECT candidate_json FROM optimization_candidates
                   WHERE run_id=? ORDER BY created_at,candidate_id""",
                (run_id,),
            ).fetchall()
        return [
            CandidateContract.model_validate_json(row["candidate_json"]).model_dump(mode="json")
            for row in rows
        ]

    def candidate(self, candidate_id: str) -> CandidateContract:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT candidate_json FROM optimization_candidates WHERE candidate_id=?",
                (candidate_id,),
            ).fetchone()
        if row is None:
            raise ValueError("candidate not found")
        return CandidateContract.model_validate_json(row["candidate_json"])

    def review_candidate(
        self, candidate_id: str, decision: str, note: str | None
    ) -> CandidateContract:
        candidate = self.candidate(candidate_id)
        if candidate.status not in {"pending_review", "manual_review"}:
            raise ValueError("candidate is not eligible for human review")
        updated = CandidateContract.model_validate({
            **candidate.model_dump(mode="json"),
            "status": decision,
            "review_note": note,
        })
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """UPDATE optimization_candidates SET candidate_json=?,review_note=?,reviewed_at=?
                   WHERE candidate_id=?""",
                (updated.model_dump_json(), note, _now(), candidate_id),
            )
            connection.commit()
        return updated

    def set_portfolio(self, run_id: str, items: list[PortfolioItemContract]) -> None:
        if [item.position for item in items] != list(range(1, len(items) + 1)):
            raise ValueError("portfolio positions must be contiguous and ordered")
        if len({item.artifact_id for item in items}) != len(items):
            raise ValueError("portfolio cannot repeat an artifact")
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if not connection.execute(
                "SELECT 1 FROM optimization_runs WHERE run_id=?", (run_id,)
            ).fetchone():
                raise ValueError("optimization run not found")
            connection.execute("DELETE FROM portfolio_items WHERE run_id=?", (run_id,))
            for item in items:
                connection.execute(
                    """INSERT INTO portfolio_items
                       (run_id,position,artifact_id,source_artifact_id,candidate_id,selected,is_original)
                       VALUES (?,?,?,?,?,?,?)""",
                    (
                        run_id, item.position, item.artifact_id, item.source_artifact_id,
                        item.candidate_id, int(item.selected), int(item.is_original),
                    ),
                )
            connection.commit()

    def portfolio(self, run_id: str) -> list[dict]:
        with self.database.connect() as connection:
            rows = connection.execute(
                """SELECT position,artifact_id,source_artifact_id,candidate_id,selected,is_original
                   FROM portfolio_items WHERE run_id=? ORDER BY position""",
                (run_id,),
            ).fetchall()
        try:
            return [
                PortfolioItemContract(
                    position=row["position"], artifact_id=row["artifact_id"],
                    source_artifact_id=row["source_artifact_id"],
                    candidate_id=row["candidate_id"], selected=bool(row["selected"]),
                    is_original=bool(row["is_original"]),
                ).model_dump(mode="json")
                for row in rows
            ]
        except ValidationError:
            raise OSError("stored portfolio is invalid") from None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
