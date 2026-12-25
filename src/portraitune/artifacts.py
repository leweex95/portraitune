"""Private, content-addressed originals and derived artifacts."""

import hashlib
import os
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .database import Database
from .images import MAX_IMAGE_BYTES, ImageValidationError, inspect_image


@dataclass(frozen=True)
class Artifact:
    artifact_id: str
    sha256: str
    kind: str
    media_type: str
    byte_length: int
    path: Path
    created_at: str


class ArtifactStore:
    def __init__(self, root: Path, database: Database, retention_days: int):
        self.root = root
        self.database = database
        self.retention_days = retention_days

    def ingest(self, paths: list[Path]) -> list[Artifact]:
        if not 10 <= len(paths) <= 20:
            raise ValueError("ingestion requires 10 to 20 selected photographs")
        results = []
        for path in paths:
            with path.open("rb") as stream:
                data = stream.read(MAX_IMAGE_BYTES + 1)
            _, media_type, suffix = inspect_image(data)
            results.append(self.add(data, "original", media_type, suffix))
        return results

    def add(
        self, data: bytes, kind: str, media_type: str, suffix: str
    ) -> Artifact:
        if kind not in {"original", "analysis", "derived"}:
            raise ValueError("invalid artifact kind")
        if len(data) > (MAX_IMAGE_BYTES if kind != "analysis" else 25_000_000):
            raise ValueError("artifact exceeds the private storage size limit")
        sha256 = hashlib.sha256(data).hexdigest()
        existing = self._find(sha256, kind)
        if existing:
            self._verify(existing)
            return existing
        folder = "originals" if kind == "original" else "artifacts"
        relative = f"{folder}/{sha256}{suffix}"
        destination = self.root / relative
        self._atomic_immutable_write(destination, data)
        now = _now()
        expires = None
        if kind != "original":
            expires = (datetime.now(timezone.utc) + timedelta(days=self.retention_days)).isoformat()
        artifact_id = str(uuid.uuid4())
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """INSERT OR IGNORE INTO artifacts
                   (artifact_id, sha256, kind, media_type, byte_length, relative_path,
                    created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (artifact_id, sha256, kind, media_type, len(data), relative, now, expires),
            )
            row = connection.execute(
                "SELECT * FROM artifacts WHERE sha256 = ? AND kind = ?", (sha256, kind)
            ).fetchone()
            connection.commit()
        return self._from_row(row)

    def get(self, artifact_id: str) -> Artifact:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM artifacts WHERE artifact_id = ?", (artifact_id,)
            ).fetchone()
        if row is None:
            raise ValueError("artifact not found")
        return self._from_row(row)

    def read(self, artifact_id: str) -> tuple[Artifact, bytes]:
        artifact = self.get(artifact_id)
        limit = MAX_IMAGE_BYTES if artifact.kind != "analysis" else 25_000_000
        if artifact.path.stat().st_size != artifact.byte_length or artifact.byte_length > limit:
            raise OSError("stored artifact size check failed")
        data = artifact.path.read_bytes()
        self._verify_data(artifact, data)
        return artifact, data

    def originals(self) -> list[Artifact]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM artifacts WHERE kind = 'original' ORDER BY created_at, artifact_id"
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def cleanup(self) -> int:
        now = _now()
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                "SELECT * FROM artifacts WHERE kind != 'original' AND expires_at <= ?", (now,)
            ).fetchall()
            for row in rows:
                self._delete_artifact_file(self.root / row["relative_path"])
                connection.execute(
                    "UPDATE operation_cache SET state = 'expired' WHERE output_artifact_id = ?",
                    (row["artifact_id"],),
                )
                connection.execute("DELETE FROM artifacts WHERE artifact_id = ?", (row["artifact_id"],))
            connection.commit()
        self._cleanup_temporary()
        return len(rows)

    def _find(self, sha256: str, kind: str) -> Artifact | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM artifacts WHERE sha256 = ? AND kind = ?", (sha256, kind)
            ).fetchone()
        return self._from_row(row) if row else None

    def _from_row(self, row) -> Artifact:
        return Artifact(
            artifact_id=row["artifact_id"],
            sha256=row["sha256"],
            kind=row["kind"],
            media_type=row["media_type"],
            byte_length=row["byte_length"],
            path=self.root / row["relative_path"],
            created_at=row["created_at"],
        )

    def _verify(self, artifact: Artifact) -> None:
        self._verify_data(artifact, artifact.path.read_bytes())

    @staticmethod
    def _verify_data(artifact: Artifact, data: bytes) -> None:
        if hashlib.sha256(data).hexdigest() != artifact.sha256:
            raise OSError("stored artifact integrity check failed")

    def _atomic_immutable_write(self, destination: Path, data: bytes) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=self.root / "tmp", prefix="artifact-")
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, destination)
            except FileExistsError:
                if hashlib.sha256(destination.read_bytes()).hexdigest() != hashlib.sha256(data).hexdigest():
                    raise OSError("immutable artifact path contains unexpected bytes")
        finally:
            Path(temporary).unlink(missing_ok=True)
        if destination.exists():
            destination.chmod(0o444)

    def _cleanup_temporary(self) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=1)
        for path in (self.root / "tmp").iterdir():
            try:
                modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            except FileNotFoundError:
                continue
            if modified < cutoff and path.is_file():
                path.unlink(missing_ok=True)

    @staticmethod
    def _delete_artifact_file(path: Path) -> None:
        if path.exists():
            path.chmod(0o600)
            path.unlink()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
