import queue
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from watcher import CollectionWatcher

from agent import pending_jobs, prepare_collection_job


class LiveDeletionTests(unittest.TestCase):
    def test_delete_and_same_content_recreate_preserve_file_sequence(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root, state = base / "root", base / "state"
            root.mkdir()
            source = root / "data.csv"
            source.write_bytes(b"A")
            received = queue.Queue()

            def finish(job_id, state_dir, *_):
                with sqlite3.connect(state_dir / "state.sqlite3") as db:
                    columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
                    job = db.execute(
                        "SELECT sequence, "
                        + ("kind" if "kind" in columns else "'content'")
                        + ", event_kind FROM jobs WHERE id=?",
                        (job_id,),
                    ).fetchone()
                    db.execute("DELETE FROM jobs WHERE id=?", (job_id,))
                (state_dir / job_id).unlink(missing_ok=True)
                received.put(job)

            watcher = CollectionWatcher(
                root,
                "eqA",
                state,
                "http://server",
                "key",
                0,
                prepare_collection_job,
                finish,
                pending_jobs,
            )
            with patch("watcher.report_pending_incidents"):
                watcher.start()
                try:
                    self.assertEqual(received.get(timeout=5)[0], 1)
                    source.unlink()
                    source.write_bytes(b"A")
                    jobs = [received.get(timeout=5), received.get(timeout=5)]
                    jobs.sort()
                    self.assertEqual(jobs[0][:2], (2, "delete"))
                    self.assertEqual(jobs[1], (3, "content", "created"))
                finally:
                    watcher.stop()

    def test_short_lived_file_still_records_delete_without_version(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root, state = base / "root", base / "state"
            root.mkdir()
            state.mkdir()
            received = queue.Queue()
            watcher = CollectionWatcher(
                root,
                "eqA",
                state,
                "http://server",
                "key",
                0,
                prepare_collection_job,
                lambda job, *_: received.put(job),
                pending_jobs,
            )
            with patch("watcher.report_pending_incidents"):
                watcher.start()
                try:
                    watcher.discover(root / "brief.tmp", created=True)
                    watcher.deleted(root / "brief.tmp")
                    job_ids = [received.get(timeout=5), received.get(timeout=5)]
                    with sqlite3.connect(state / "state.sqlite3") as db:
                        jobs = [
                            db.execute(
                                "SELECT kind, sequence FROM jobs WHERE id=?", (job_id,)
                            ).fetchone()
                            for job_id in job_ids
                        ]
                        failures = db.execute(
                            "SELECT count(*) FROM capture_failures"
                        ).fetchone()[0]
                    self.assertEqual(
                        sorted(jobs, key=lambda row: row[1]),
                        [("create_missing", 1), ("delete", 2)],
                    )
                    self.assertEqual(failures, 1)
                finally:
                    watcher.stop()
