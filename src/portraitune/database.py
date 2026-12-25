"""SQLite connection setup and the private v1 state store."""

import sqlite3
from pathlib import Path


class _ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


_SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS artifacts (
  artifact_id TEXT PRIMARY KEY,
  sha256 TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('original', 'analysis', 'derived')),
  media_type TEXT NOT NULL,
  byte_length INTEGER NOT NULL CHECK(byte_length >= 0),
  relative_path TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT,
  UNIQUE(sha256, kind)
);
CREATE INDEX IF NOT EXISTS artifacts_expiry ON artifacts(expires_at);
CREATE TABLE IF NOT EXISTS executions (
  execution_id TEXT PRIMARY KEY,
  status TEXT NOT NULL CHECK(status IN ('queued', 'running', 'completed', 'failed', 'interrupted')),
  operation TEXT NOT NULL CHECK(operation IN ('analyze', 'edit')),
  provider TEXT NOT NULL,
  requested_model TEXT NOT NULL,
  prompt TEXT NOT NULL,
  prompt_version TEXT NOT NULL,
  parameters_json TEXT NOT NULL,
  independent INTEGER NOT NULL,
  max_inferences INTEGER NOT NULL,
  max_generations INTEGER NOT NULL,
  max_cost_usd TEXT NOT NULL,
  request_cost_reserve_usd TEXT NOT NULL,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT,
  heartbeat_at TEXT,
  error_code TEXT
);
CREATE TABLE IF NOT EXISTS execution_tasks (
  task_id TEXT PRIMARY KEY,
  execution_id TEXT NOT NULL REFERENCES executions(execution_id) ON DELETE CASCADE,
  ordinal INTEGER NOT NULL,
  input_artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
  state TEXT NOT NULL CHECK(state IN ('pending', 'running', 'completed', 'failed', 'uncertain')),
  cache_key TEXT NOT NULL,
  output_artifact_id TEXT REFERENCES artifacts(artifact_id) ON DELETE SET NULL,
  provenance_id TEXT,
  cache_hit INTEGER NOT NULL DEFAULT 0,
  billable INTEGER NOT NULL DEFAULT 0,
  started_at TEXT,
  finished_at TEXT,
  error_code TEXT,
  UNIQUE(execution_id, ordinal)
);
CREATE INDEX IF NOT EXISTS tasks_execution_state ON execution_tasks(execution_id, state);
CREATE TABLE IF NOT EXISTS provenance (
  provenance_id TEXT PRIMARY KEY,
  execution_id TEXT NOT NULL REFERENCES executions(execution_id),
  task_id TEXT NOT NULL UNIQUE REFERENCES execution_tasks(task_id),
  output_artifact_id TEXT NOT NULL,
  provider TEXT NOT NULL,
  requested_model TEXT NOT NULL,
  served_model TEXT,
  prompt_version TEXT NOT NULL,
  parameters_sha256 TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT NOT NULL,
  latency_ms INTEGER NOT NULL,
  input_tokens INTEGER,
  output_tokens INTEGER,
  cost_usd TEXT,
  cost_status TEXT NOT NULL CHECK(cost_status IN ('measured', 'estimated', 'unavailable')),
  provider_request_id TEXT
);
CREATE TABLE IF NOT EXISTS operation_cache (
  cache_key TEXT PRIMARY KEY,
  state TEXT NOT NULL CHECK(state IN ('running', 'completed', 'uncertain', 'failed', 'expired')),
  owner_task_id TEXT,
  output_artifact_id TEXT REFERENCES artifacts(artifact_id) ON DELETE SET NULL,
  provenance_id TEXT,
  updated_at TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path
        if self.path.is_symlink():
            raise ValueError("SQLite database path cannot be a symlink")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript(_SCHEMA)
            connection.execute("PRAGMA journal_mode = WAL")

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.path, timeout=5, isolation_level=None, factory=_ClosingConnection
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection
