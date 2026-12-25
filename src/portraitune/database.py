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
  provenance_inputs_json TEXT NOT NULL DEFAULT '[]',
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
  provider_request_id TEXT,
  input_artifact_ids_json TEXT NOT NULL DEFAULT '[]',
  input_sha256 TEXT
);
CREATE TABLE IF NOT EXISTS operation_cache (
  cache_key TEXT PRIMARY KEY,
  state TEXT NOT NULL CHECK(state IN ('running', 'completed', 'uncertain', 'failed', 'expired')),
  owner_task_id TEXT,
  output_artifact_id TEXT REFERENCES artifacts(artifact_id) ON DELETE SET NULL,
  provenance_id TEXT,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS optimization_runs (
  run_id TEXT PRIMARY KEY,
  state TEXT NOT NULL,
  request_json TEXT NOT NULL,
  progress TEXT NOT NULL,
  error_code TEXT,
  report_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  finished_at TEXT
);
CREATE TABLE IF NOT EXISTS optimization_candidates (
  candidate_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES optimization_runs(run_id) ON DELETE CASCADE,
  source_artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
  artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
  candidate_json TEXT NOT NULL,
  review_note TEXT,
  reviewed_at TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS candidates_run ON optimization_candidates(run_id, created_at);
CREATE TABLE IF NOT EXISTS portfolio_items (
  run_id TEXT NOT NULL REFERENCES optimization_runs(run_id) ON DELETE CASCADE,
  position INTEGER NOT NULL,
  artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
  source_artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
  candidate_id TEXT REFERENCES optimization_candidates(candidate_id),
  selected INTEGER NOT NULL DEFAULT 1,
  is_original INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(run_id, position),
  UNIQUE(run_id, artifact_id)
);
CREATE TABLE IF NOT EXISTS benchmark_manifests (
  benchmark_id TEXT NOT NULL,
  version INTEGER NOT NULL CHECK(version >= 1),
  content_sha256 TEXT NOT NULL,
  manifest_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY(benchmark_id, version)
);
CREATE TABLE IF NOT EXISTS evaluation_generations (
  generation_id TEXT PRIMARY KEY,
  benchmark_id TEXT NOT NULL,
  manifest_version INTEGER NOT NULL,
  sample_id TEXT NOT NULL,
  subject_group_id TEXT NOT NULL,
  configuration_id TEXT NOT NULL,
  candidate_id TEXT REFERENCES optimization_candidates(candidate_id),
  output_artifact_id TEXT REFERENCES artifacts(artifact_id),
  execution_id TEXT,
  replicate_index INTEGER NOT NULL CHECK(replicate_index BETWEEN 1 AND 1000),
  independent_replicate INTEGER NOT NULL CHECK(independent_replicate IN (0,1)),
  cached_execution INTEGER NOT NULL CHECK(cached_execution IN (0,1)),
  observation_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY(benchmark_id, manifest_version)
    REFERENCES benchmark_manifests(benchmark_id, version),
  UNIQUE(benchmark_id, manifest_version, sample_id, configuration_id, replicate_index),
  UNIQUE(benchmark_id, manifest_version, candidate_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS evaluation_execution_once
  ON evaluation_generations(execution_id) WHERE execution_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS evaluation_judgments (
  judgment_id TEXT PRIMARY KEY,
  generation_id TEXT NOT NULL REFERENCES evaluation_generations(generation_id),
  reviewer_id TEXT NOT NULL,
  judgment_json TEXT NOT NULL,
  reviewed_at TEXT NOT NULL,
  UNIQUE(generation_id, reviewer_id)
);
CREATE TABLE IF NOT EXISTS blind_review_pairs (
  pair_id TEXT PRIMARY KEY,
  generation_id TEXT NOT NULL REFERENCES evaluation_generations(generation_id),
  left_artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
  right_artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
  candidate_on_left INTEGER NOT NULL CHECK(candidate_on_left IN (0,1)),
  reviewer_id TEXT NOT NULL DEFAULT '',
  expires_at TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS blind_preference_judgments (
  pair_id TEXT NOT NULL REFERENCES blind_review_pairs(pair_id),
  generation_id TEXT NOT NULL REFERENCES evaluation_generations(generation_id),
  reviewer_id TEXT NOT NULL,
  winner TEXT NOT NULL CHECK(winner IN ('left','right','tie','uncertain')),
  judgment_json TEXT NOT NULL,
  reviewed_at TEXT NOT NULL,
  PRIMARY KEY(pair_id, reviewer_id),
  UNIQUE(generation_id, reviewer_id)
);
CREATE TABLE IF NOT EXISTS evaluation_experiments (
  experiment_id TEXT PRIMARY KEY,
  benchmark_id TEXT NOT NULL,
  manifest_version INTEGER NOT NULL,
  state TEXT NOT NULL,
  reason TEXT NOT NULL,
  experiment_json TEXT NOT NULL,
  approved_by TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY(benchmark_id, manifest_version)
    REFERENCES benchmark_manifests(benchmark_id, version)
);
CREATE TABLE IF NOT EXISTS evaluation_experiment_runs (
  experiment_id TEXT NOT NULL REFERENCES evaluation_experiments(experiment_id),
  run_id TEXT NOT NULL UNIQUE REFERENCES optimization_runs(run_id),
  generations_reserved INTEGER NOT NULL CHECK(generations_reserved >= 0),
  inferences_reserved INTEGER NOT NULL CHECK(inferences_reserved >= 0),
  spend_reserved_usd TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY(experiment_id, run_id)
);
CREATE TABLE IF NOT EXISTS promotion_history (
  event_id TEXT PRIMARY KEY,
  experiment_id TEXT NOT NULL REFERENCES evaluation_experiments(experiment_id),
  action TEXT NOT NULL CHECK(action IN ('promote','rollback')),
  configuration_id TEXT NOT NULL,
  previous_configuration_id TEXT,
  approved_by TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evaluation_runtime_state (
  singleton_id INTEGER PRIMARY KEY CHECK(singleton_id = 1),
  active_configuration_id TEXT
);
INSERT OR IGNORE INTO evaluation_runtime_state(singleton_id, active_configuration_id)
  VALUES (1, NULL);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path
        if self.path.is_symlink():
            raise ValueError("SQLite database path cannot be a symlink")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript(_SCHEMA)
            self._migrate(connection)
            connection.execute("PRAGMA journal_mode = WAL")

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.path, timeout=5, isolation_level=None, factory=_ClosingConnection
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    @staticmethod
    def _migrate(connection: sqlite3.Connection) -> None:
        additions = {
            "executions": (
                "provenance_inputs_json",
                "TEXT NOT NULL DEFAULT '[]'",
            ),
            "provenance": (
                "input_artifact_ids_json",
                "TEXT NOT NULL DEFAULT '[]'",
            ),
        }
        for table, (column, declaration) in additions.items():
            columns = {
                row["name"] for row in connection.execute(f"PRAGMA table_info({table})")
            }
            if column not in columns:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
        blind_pair_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(blind_review_pairs)")
        }
        if "reviewer_id" not in blind_pair_columns:
            connection.execute(
                "ALTER TABLE blind_review_pairs ADD COLUMN reviewer_id TEXT NOT NULL DEFAULT ''"
            )
        provenance_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(provenance)")
        }
        if "input_sha256" not in provenance_columns:
            connection.execute("ALTER TABLE provenance ADD COLUMN input_sha256 TEXT")
