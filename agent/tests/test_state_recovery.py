import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from recovery import recover_local_state

from agent import prepare_collection_job


class LocalStateRecoveryTests(unittest.TestCase):
    def test_missing_db_reuses_maximum_server_sequence_and_reports_loss(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "root"
            root.mkdir()
            (root / "data.csv").write_bytes(b"current")
            state = Path(directory) / "state"
            get = Mock()
            get.json.return_value = {"equipment": "eqA", "files": {"data.csv": 4}}
            with (
                patch("recovery.requests.get", return_value=get),
                patch("recovery.requests.post") as post,
            ):
                recover_local_state(state, "eqA", "http://server", "key", 0)
            self.assertEqual(post.call_args.kwargs["json"]["kind"], "local_state_lost")
            job = prepare_collection_job(root, "data.csv", "eqA", state)
            with sqlite3.connect(state / "state.sqlite3") as db:
                self.assertEqual(
                    db.execute(
                        "SELECT sequence FROM jobs WHERE id=?", (job,)
                    ).fetchone(),
                    (5,),
                )

    def test_first_start_without_server_history_is_not_reported_as_loss(self):
        with tempfile.TemporaryDirectory() as directory:
            get = Mock()
            get.json.return_value = {"equipment": "eqA", "files": {}}
            with (
                patch("recovery.requests.get", return_value=get),
                patch("recovery.requests.post") as post,
            ):
                recover_local_state(Path(directory), "eqA", "http://server", "key", 0)
            post.assert_not_called()

    def test_corrupt_state_is_preserved_and_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "state.sqlite3").write_bytes(b"not a database")
            get = Mock()
            get.json.return_value = {"equipment": "eqA", "files": {}}
            with (
                patch("recovery.requests.get", return_value=get),
                patch("recovery.requests.post") as post,
            ):
                recover_local_state(state, "eqA", "http://server", "key", 0)
            self.assertTrue(list(state.glob("state.sqlite3.damaged-*")))
            self.assertEqual(post.call_args.kwargs["json"]["kind"], "local_state_lost")

    def test_failed_read_is_retried_without_new_filesystem_event(self):
        import time

        from watcher import CollectionWatcher

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "root"
            root.mkdir()
            (root / "data.csv").write_bytes(b"current")
            state = Path(directory) / "state"
            attempts = []

            def prepare(*args):
                attempts.append(1)
                if len(attempts) <= 3:
                    raise OSError("temporary read failure")
                return prepare_collection_job(*args)

            watcher = CollectionWatcher(
                root,
                "eqA",
                state,
                "http://server",
                "key",
                1,
                prepare,
                Mock(),
                lambda *_: [],
            )
            watcher.read_retry_interval = 0.05
            with patch("watcher.report_pending_incidents"):
                watcher.start()
                try:
                    deadline = time.monotonic() + 5
                    while len(attempts) < 4 and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertGreaterEqual(len(attempts), 4)
                finally:
                    watcher.stop()
