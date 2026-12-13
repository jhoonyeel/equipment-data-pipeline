import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from incidents import report_pending_incidents
from watcher import CollectionWatcher

from agent import pending_jobs, prepare_collection_job


class RestartDeletionTests(unittest.TestCase):
    def test_missing_previously_observed_file_creates_ordered_deletion_once(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root, state = base / "root", base / "state"
            root.mkdir()
            source = root / "file.csv"
            source.write_text("A")
            first = prepare_collection_job(root, "file.csv", "eqA", state)
            source.unlink()
            watcher = CollectionWatcher(
                root,
                "eqA",
                state,
                "http://server",
                "key",
                1,
                prepare_collection_job,
                Mock(),
                pending_jobs,
            )
            watcher._reconcile_deleted()
            watcher._reconcile_deleted()
            with sqlite3.connect(state / "state.sqlite3") as db:
                jobs = db.execute(
                    "SELECT id, sequence, kind FROM jobs ORDER BY sequence"
                ).fetchall()
            self.assertEqual(jobs[0], (first, 1, "content"))
            self.assertEqual(jobs[1][1:], (2, "delete"))
            self.assertEqual(len(jobs), 2)
            self.assertFalse((state / jobs[1][0]).exists())

    def test_capture_failure_is_reported_once_after_server_acknowledges(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            with sqlite3.connect(state / "state.sqlite3") as db:
                db.execute(
                    "CREATE TABLE capture_failures (equipment TEXT, path TEXT, error TEXT)"
                )
                db.execute(
                    "INSERT INTO capture_failures VALUES (?, ?, ?)",
                    ("eqA", "file.csv", "read failed"),
                )
            response = Mock()
            with patch("incidents.requests.post", return_value=response) as post:
                report_pending_incidents(state, "eqA", "http://server", "key")
                report_pending_incidents(state, "eqA", "http://server", "key")
            self.assertEqual(post.call_count, 1)
            self.assertEqual(post.call_args.kwargs["json"]["kind"], "capture_failure")

    def test_inaccessible_path_is_not_treated_as_deleted(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root, state = base / "root", base / "state"
            root.mkdir()
            source = root / "file.csv"
            source.write_text("A")
            prepare_collection_job(root, "file.csv", "eqA", state)
            watcher = CollectionWatcher(
                root,
                "eqA",
                state,
                "http://server",
                "key",
                1,
                prepare_collection_job,
                Mock(),
                pending_jobs,
            )
            original_stat = Path.stat

            def inaccessible(path, *args, **kwargs):
                if path == source:
                    raise PermissionError(13, "access denied")
                return original_stat(path, *args, **kwargs)

            with patch.object(Path, "stat", inaccessible):
                watcher._reconcile_deleted()
            with sqlite3.connect(state / "state.sqlite3") as db:
                self.assertEqual(
                    db.execute("SELECT count(*) FROM observed").fetchone()[0], 1
                )
                self.assertEqual(
                    db.execute("SELECT count(*) FROM jobs").fetchone()[0], 1
                )
