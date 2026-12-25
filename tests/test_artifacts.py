import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from portraitune.artifacts import ArtifactStore
from portraitune.config import Settings, ensure_private_root
from portraitune.database import Database
from tests.helpers import photo_paths


class ArtifactStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "private"
        self.root.mkdir()
        (self.root / "originals").mkdir()
        (self.root / "artifacts").mkdir()
        (self.root / "tmp").mkdir()
        self.database = Database(self.root / "state.sqlite3")
        self.store = ArtifactStore(self.root, self.database, retention_days=30)

    def test_ingestion_deduplicates_content_and_stores_outside_checkout(self):
        inputs = photo_paths(Path(self.temp.name), count=10)
        records = self.store.ingest(inputs)
        self.assertEqual(len(records), 10)
        self.assertEqual(len({record.artifact_id for record in records}), 1)
        self.assertEqual(len({record.sha256 for record in records}), 1)
        self.assertTrue(all(record.path.is_relative_to(self.root) for record in records))
        with self.database.connect() as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM artifacts WHERE kind='original'"
            ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_original_is_read_only_and_integrity_checked(self):
        inputs = photo_paths(Path(self.temp.name), count=10)
        artifact = self.store.ingest(inputs)[0]
        original_bytes = artifact.path.read_bytes()
        self.assertEqual(artifact.path.stat().st_mode & 0o222, 0)
        inputs[0].write_bytes(b"the source changed after ingestion")
        self.assertEqual(self.store.read(artifact.artifact_id)[1], original_bytes)

    def test_ingestion_rejects_out_of_range_photo_counts(self):
        paths = photo_paths(Path(self.temp.name), count=9)
        with self.assertRaises(ValueError):
            self.store.ingest(paths)
        paths = photo_paths(Path(self.temp.name), count=21)
        with self.assertRaises(ValueError):
            self.store.ingest(paths)

    def test_cleanup_removes_expired_derivatives_but_never_originals(self):
        originals = self.store.ingest(photo_paths(Path(self.temp.name), count=10))
        derived = self.store.add(b"private analysis", "analysis", "text/plain", ".txt")
        with self.database.connect() as connection:
            connection.execute(
                "UPDATE artifacts SET expires_at='2000-01-01T00:00:00+00:00' WHERE artifact_id=?",
                (derived.artifact_id,),
            )
        self.assertEqual(self.store.cleanup(), 1)
        self.assertFalse(derived.path.exists())
        self.assertTrue(originals[0].path.exists())
        self.assertEqual(len(self.store.originals()), 1)

    def test_data_root_inside_git_is_rejected(self):
        repo_root = Path(__file__).resolve().parents[1]
        settings = Settings(data_dir=repo_root)
        with self.assertRaisesRegex(ValueError, "outside every Git checkout"):
            ensure_private_root(settings)


if __name__ == "__main__":
    unittest.main()
