"""Atomic execution/task transitions and persistent result-cache records."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from .database import Database


class ExecutionBusy(RuntimeError):
    pass


class ExecutionBudgetError(RuntimeError):
    pass


class CacheBusy(RuntimeError):
    pass


class ExecutionStore:
    def __init__(self, database: Database):
        self.database = database

    def create(
        self, request, cache_keys: list[str], provenance_inputs: list[str] | None = None
    ) -> str:
        execution_id = str(uuid.uuid4())
        now = _now()
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """INSERT INTO executions
                (execution_id, status, operation, provider, requested_model, prompt,
                 prompt_version, parameters_json, independent, provenance_inputs_json,
                 max_inferences,
                 max_generations, max_cost_usd, request_cost_reserve_usd, created_at)
                VALUES (?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    execution_id, request.operation, request.provider, request.model,
                    request.prompt, request.prompt_version,
                    json.dumps(request.parameters, sort_keys=True, separators=(",", ":")),
                    int(request.independent),
                    json.dumps(sorted(set(provenance_inputs or [])), separators=(",", ":")),
                    request.max_inferences,
                    request.max_generations, str(request.max_cost_usd),
                    str(request.request_cost_reserve_usd), now,
                ),
            )
            for ordinal, (artifact_id, cache_key) in enumerate(
                zip(request.artifact_ids, cache_keys, strict=True)
            ):
                connection.execute(
                    """INSERT INTO execution_tasks
                    (task_id, execution_id, ordinal, input_artifact_id, state, cache_key)
                    VALUES (?, ?, ?, ?, 'pending', ?)""",
                    (str(uuid.uuid4()), execution_id, ordinal, artifact_id, cache_key),
                )
            connection.commit()
        return execution_id

    def get(self, execution_id: str):
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
            ).fetchone()
        if row is None:
            raise ValueError("execution not found")
        return dict(row)

    def tasks(self, execution_id: str):
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM execution_tasks WHERE execution_id = ? ORDER BY ordinal",
                (execution_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def start(self, execution_id: str, max_concurrency: int, stale_after: int) -> None:
        now = datetime.now(timezone.utc)
        cutoff = (now - timedelta(seconds=stale_after)).isoformat()
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT status, heartbeat_at FROM executions WHERE execution_id = ?",
                (execution_id,),
            ).fetchone()
            if row is None:
                raise ValueError("execution not found")
            if row["status"] == "running":
                self._mark_stale(connection, execution_id, cutoff)
                row = connection.execute(
                    "SELECT status FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                if row["status"] == "running":
                    raise ExecutionBusy("execution is already active")
            if row["status"] not in {"queued", "interrupted"}:
                raise ValueError("only queued or interrupted executions can run")
            active_rows = connection.execute(
                "SELECT execution_id FROM executions WHERE status='running'"
            ).fetchall()
            for active_row in active_rows:
                self._mark_stale(connection, active_row["execution_id"], cutoff)
            active = connection.execute(
                "SELECT COUNT(*) FROM executions WHERE status = 'running'"
            ).fetchone()[0]
            if active >= max_concurrency:
                raise ExecutionBusy("configured concurrency limit reached")
            connection.execute(
                """UPDATE executions SET status = 'running',
                   started_at = COALESCE(started_at, ?), finished_at = NULL,
                   heartbeat_at = ?, error_code = NULL WHERE execution_id = ?""",
                (now.isoformat(), now.isoformat(), execution_id),
            )
            connection.commit()

    def claim_task(self, task_id: str):
        now = _now()
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            task = connection.execute(
                """SELECT t.*, e.operation, e.independent, e.max_inferences,
                   e.max_generations, e.max_cost_usd, e.request_cost_reserve_usd
                   FROM execution_tasks t JOIN executions e USING(execution_id)
                   WHERE task_id = ?""",
                (task_id,),
            ).fetchone()
            if task is None or task["state"] != "pending":
                connection.commit()
                return "skip", None
            if not task["independent"]:
                cached = self._cached_result(connection, task, now)
                if cached:
                    connection.commit()
                    return "cached", dict(cached)
            self._check_budget(connection, task)
            cache = connection.execute(
                "SELECT state FROM operation_cache WHERE cache_key = ?", (task["cache_key"],)
            ).fetchone()
            if cache and cache["state"] in {"running", "uncertain"}:
                raise CacheBusy("matching provider operation is active or uncertain")
            if not task["independent"]:
                connection.execute(
                    """INSERT INTO operation_cache(cache_key, state, owner_task_id, updated_at)
                    VALUES (?, 'running', ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET state='running',
                    owner_task_id=excluded.owner_task_id, output_artifact_id=NULL,
                    provenance_id=NULL, updated_at=excluded.updated_at""",
                    (task["cache_key"], task_id, now),
                )
            connection.execute(
                """UPDATE execution_tasks SET state='running', billable=1, started_at=?
                   WHERE task_id=? AND state='pending'""",
                (now, task_id),
            )
            connection.execute(
                "UPDATE executions SET heartbeat_at=? WHERE execution_id=?",
                (now, task["execution_id"]),
            )
            connection.commit()
            return "claimed", dict(task)

    def complete_task(self, task_id: str, output, provenance: dict, independent: bool) -> None:
        now = _now()
        provenance_id = str(uuid.uuid4())
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            task = connection.execute(
                "SELECT execution_id, cache_key FROM execution_tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if task is None:
                raise ValueError("execution task not found")
            connection.execute(
                """INSERT INTO provenance
                   (provenance_id, execution_id, task_id, output_artifact_id, provider,
                    requested_model, served_model, prompt_version, parameters_sha256,
                    started_at, finished_at, latency_ms, input_tokens, output_tokens,
                    cost_usd, cost_status, provider_request_id, input_artifact_ids_json,
                    input_sha256)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    provenance_id, task["execution_id"], task_id, output.artifact_id,
                    provenance["provider"], provenance["requested_model"],
                    provenance["served_model"], provenance["prompt_version"],
                    provenance["parameters_sha256"], provenance["started_at"],
                    provenance["finished_at"], provenance["latency_ms"],
                    provenance["input_tokens"], provenance["output_tokens"],
                    provenance["cost_usd"], provenance["cost_status"],
                    provenance["provider_request_id"],
                    json.dumps(provenance.get("input_artifact_ids", []), separators=(",", ":")),
                    provenance.get("input_sha256"),
                ),
            )
            connection.execute(
                """UPDATE execution_tasks SET state='completed', output_artifact_id=?,
                   provenance_id=?, finished_at=?, error_code=NULL WHERE task_id=?""",
                (output.artifact_id, provenance_id, now, task_id),
            )
            if not independent:
                connection.execute(
                    """UPDATE operation_cache SET state='completed', output_artifact_id=?,
                       provenance_id=?, updated_at=? WHERE cache_key=?""",
                    (output.artifact_id, provenance_id, now, task["cache_key"]),
                )
            connection.commit()

    def fail_task(self, task_id: str, error_code: str, uncertain: bool) -> None:
        state = "uncertain" if uncertain else "failed"
        now = _now()
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT cache_key, execution_id, billable FROM execution_tasks WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if row is None:
                raise ValueError("execution task not found")
            connection.execute(
                """UPDATE execution_tasks SET state=?, error_code=?, finished_at=?,
                   billable=? WHERE task_id=?""",
                (state, error_code, now, int(uncertain and row["billable"]), task_id),
            )
            connection.execute(
                "UPDATE executions SET error_code=?, heartbeat_at=? WHERE execution_id=?",
                (error_code, now, row["execution_id"]),
            )
            connection.execute(
                """UPDATE operation_cache SET state=?, updated_at=?
                   WHERE cache_key=? AND owner_task_id=?""",
                (state, now, row["cache_key"], task_id),
            )
            connection.commit()

    def invalidate_cached_task(self, task_id: str) -> None:
        now = _now()
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT cache_key FROM execution_tasks WHERE task_id=?", (task_id,)
            ).fetchone()
            if row:
                connection.execute(
                    """UPDATE execution_tasks SET state='failed', error_code='cache_integrity',
                       finished_at=? WHERE task_id=?""",
                    (now, task_id),
                )
                connection.execute(
                    """UPDATE operation_cache SET state='expired', updated_at=?
                       WHERE cache_key=?""",
                    (now, row["cache_key"]),
                )
            connection.commit()

    def finish(self, execution_id: str) -> str:
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            running = connection.execute(
                """SELECT task_id, cache_key FROM execution_tasks
                   WHERE execution_id=? AND state='running'""",
                (execution_id,),
            ).fetchall()
            for task in running:
                connection.execute(
                    """UPDATE execution_tasks SET state='uncertain',
                       error_code='interrupted', finished_at=? WHERE task_id=?""",
                    (_now(), task["task_id"]),
                )
                connection.execute(
                    """UPDATE operation_cache SET state='uncertain', updated_at=?
                       WHERE cache_key=? AND owner_task_id=?""",
                    (_now(), task["cache_key"], task["task_id"]),
                )
            states = [
                row["state"] for row in connection.execute(
                    "SELECT state FROM execution_tasks WHERE execution_id=?", (execution_id,)
                )
            ]
            if "uncertain" in states or "pending" in states:
                status = "interrupted"
            elif "failed" in states:
                status = "failed"
            else:
                status = "completed"
            execution = connection.execute(
                "SELECT max_cost_usd FROM executions WHERE execution_id=?", (execution_id,)
            ).fetchone()
            spent = self._budget_used(connection, execution_id)
            if spent > Decimal(execution["max_cost_usd"]):
                status = "failed"
                connection.execute(
                    "UPDATE executions SET error_code='budget_exceeded' WHERE execution_id=?",
                    (execution_id,),
                )
            connection.execute(
                """UPDATE executions SET status=?, finished_at=?, heartbeat_at=NULL
                   WHERE execution_id=?""",
                (status, _now(), execution_id),
            )
            connection.commit()
        return status

    def list(self) -> list[dict]:
        with self.database.connect() as connection:
            rows = connection.execute(
                """SELECT e.execution_id, e.status, e.operation, e.provider,
                   e.requested_model, e.created_at, COUNT(t.task_id) AS task_count,
                   SUM(CASE WHEN t.state='completed' THEN 1 ELSE 0 END) AS completed_count
                   FROM executions e LEFT JOIN execution_tasks t USING(execution_id)
                   GROUP BY e.execution_id ORDER BY e.created_at DESC"""
            ).fetchall()
        return [dict(row) for row in rows]

    def provenance(self, execution_id: str) -> list[dict]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM provenance WHERE execution_id=? ORDER BY started_at",
                (execution_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def task_provenance(self, task_id: str) -> dict | None:
        with self.database.connect() as connection:
            row = connection.execute(
                """SELECT p.* FROM execution_tasks t
                   LEFT JOIN provenance p ON p.provenance_id=t.provenance_id
                   WHERE t.task_id=?""",
                (task_id,),
            ).fetchone()
        if row is None or row["provenance_id"] is None:
            return None
        value = dict(row)
        value["input_artifact_ids"] = json.loads(
            value.pop("input_artifact_ids_json", "[]")
        )
        return value

    def expire_task_cache(self, task_id: str) -> None:
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT cache_key FROM execution_tasks WHERE task_id=?", (task_id,)
            ).fetchone()
            if row is not None:
                connection.execute(
                    """UPDATE execution_tasks SET state='pending', cache_hit=0,
                       output_artifact_id=NULL, provenance_id=NULL, finished_at=NULL
                       WHERE task_id=?""",
                    (task_id,),
                )
                connection.execute(
                    "UPDATE operation_cache SET state='expired' WHERE cache_key=?",
                    (row["cache_key"],),
                )
            connection.commit()

    def _cached_result(self, connection, task, now: str):
        row = connection.execute(
            """SELECT c.state, c.output_artifact_id, c.provenance_id, a.relative_path
               FROM operation_cache c LEFT JOIN artifacts a
               ON a.artifact_id=c.output_artifact_id WHERE c.cache_key=?""",
            (task["cache_key"],),
        ).fetchone()
        if not row or row["state"] != "completed":
            return None
        if not row["relative_path"]:
            connection.execute(
                "UPDATE operation_cache SET state='expired', updated_at=? WHERE cache_key=?",
                (now, task["cache_key"]),
            )
            return None
        connection.execute(
            """UPDATE execution_tasks SET state='completed', cache_hit=1,
               output_artifact_id=?, provenance_id=?, finished_at=? WHERE task_id=?""",
            (row["output_artifact_id"], row["provenance_id"], now, task["task_id"]),
        )
        return row

    @staticmethod
    def _check_budget(connection, task) -> None:
        execution_id = task["execution_id"]
        counts = connection.execute(
            """SELECT COUNT(*) AS inferences
               FROM execution_tasks t JOIN executions e USING(execution_id)
               WHERE t.execution_id=? AND t.billable=1""",
            (execution_id,),
        ).fetchone()
        inferences = counts["inferences"] or 0
        generations = inferences if task["operation"] == "edit" else 0
        next_reserve = Decimal(task["request_cost_reserve_usd"])
        if inferences + 1 > task["max_inferences"]:
            raise ExecutionBudgetError("per-run inference limit reached")
        if task["operation"] == "edit" and generations + 1 > task["max_generations"]:
            raise ExecutionBudgetError("per-run generation limit reached")
        if ExecutionStore._budget_used(connection, execution_id) + next_reserve > Decimal(task["max_cost_usd"]):
            raise ExecutionBudgetError("per-run monetary limit reached")

    @staticmethod
    def _budget_used(connection, execution_id: str) -> Decimal:
        rows = connection.execute(
            """SELECT e.request_cost_reserve_usd, p.cost_usd, p.cost_status
               FROM execution_tasks t JOIN executions e USING(execution_id)
               LEFT JOIN provenance p ON p.task_id=t.task_id
               WHERE t.execution_id=? AND t.billable=1""",
            (execution_id,),
        ).fetchall()
        amounts = []
        for row in rows:
            reserve = Decimal(row["request_cost_reserve_usd"])
            actual = Decimal(row["cost_usd"]) if row["cost_usd"] is not None else Decimal(0)
            amounts.append(max(reserve, actual))
        return sum(amounts, Decimal(0))

    def _mark_stale(self, connection, execution_id: str, cutoff: str) -> None:
        row = connection.execute(
            "SELECT heartbeat_at FROM executions WHERE execution_id=?", (execution_id,)
        ).fetchone()
        if row["heartbeat_at"] and row["heartbeat_at"] >= cutoff:
            return
        tasks = connection.execute(
            "SELECT task_id, cache_key FROM execution_tasks WHERE execution_id=? AND state='running'",
            (execution_id,),
        ).fetchall()
        now = _now()
        for task in tasks:
            connection.execute(
                """UPDATE execution_tasks SET state='uncertain', error_code='interrupted',
                   finished_at=? WHERE task_id=?""",
                (now, task["task_id"]),
            )
            connection.execute(
                """UPDATE operation_cache SET state='uncertain', updated_at=?
                   WHERE cache_key=? AND owner_task_id=?""",
                (now, task["cache_key"], task["task_id"]),
            )
        connection.execute(
            """UPDATE executions SET status='interrupted', finished_at=?, error_code='interrupted'
               WHERE execution_id=?""",
            (now, execution_id),
        )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
