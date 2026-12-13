import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from recovery import recover_local_state
from watcher import CollectionWatcher

from agent import pending_jobs, prepare_collection_job, send_once


def wait_for(predicate, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.03)
    raise AssertionError("기대한 처리가 시간 안에 시작되지 않았습니다.")


class WatchProgressTests(unittest.TestCase):
    def test_transient_http_failure_yields_without_discarding_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "job").write_bytes(b"data")
            with sqlite3.connect(state / "state.sqlite3") as db:
                db.execute(
                    "CREATE TABLE jobs (id TEXT PRIMARY KEY, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)"
                )
                db.execute(
                    "INSERT INTO jobs VALUES (?, ?, ?, ?, ?)",
                    ("job", "eqA", "a.csv", 1, "hash"),
                )
            with patch(
                "agent.requests.get", side_effect=requests.ConnectionError("offline")
            ):
                self.assertFalse(send_once("job", state, "http://server", "key", 1))
            self.assertEqual((state / "job").read_bytes(), b"data")
            with sqlite3.connect(state / "state.sqlite3") as db:
                self.assertEqual(
                    db.execute("SELECT count(*) FROM jobs").fetchone()[0], 1
                )

    def test_offline_restart_preserves_captured_copy_and_resumes_in_order(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root, state = base / "root", base / "state"
            root.mkdir()
            source = root / "data.csv"
            source.write_bytes(b"A")
            connected = threading.Event()
            response = Mock()
            response.json.return_value = {"equipment": "eqA", "files": {"data.csv": 4}}

            def get_server(*_args, **_kwargs):
                if not connected.is_set():
                    raise requests.ConnectionError("offline")
                return response

            def build():
                return CollectionWatcher(
                    root,
                    "eqA",
                    state,
                    "http://server",
                    "key",
                    0.1,
                    prepare_collection_job,
                    Mock(return_value=False),
                    pending_jobs,
                    recover_local_state,
                )

            def captured():
                with sqlite3.connect(state / "state.sqlite3") as db:
                    exists = db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'"
                    ).fetchone()
                    return (
                        db.execute(
                            "SELECT id, sequence FROM jobs ORDER BY rowid"
                        ).fetchall()
                        if exists
                        else []
                    )

            with (
                patch("recovery.requests.get", side_effect=get_server),
                patch("recovery.requests.post"),
                patch("watcher.report_pending_incidents"),
            ):
                first = build()
                first.start()
                before = wait_for(lambda: captured() if len(captured()) == 1 else None)
                first.stop()
                self.assertTrue(all(not thread.is_alive() for thread in first.threads))
                self.assertEqual((state / before[0][0]).read_bytes(), b"A")
                second = build()
                second.start()
                try:
                    source.write_bytes(b"B")
                    rows = wait_for(
                        lambda: captured() if len(captured()) == 2 else None
                    )
                    self.assertEqual([row[1] for row in rows], [None, None])
                    connected.set()
                    rows = wait_for(
                        lambda: (
                            captured()
                            if [row[1] for row in captured()] == [5, 6]
                            else None
                        )
                    )
                    self.assertEqual(
                        [(state / row[0]).read_bytes() for row in rows], [b"A", b"B"]
                    )
                finally:
                    second.stop()

    def test_offline_first_start_captures_versions_before_sequence_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root, state = base / "root", base / "state"
            root.mkdir()
            source = root / "data.csv"
            source.write_bytes(b"A")
            connected = threading.Event()
            response = Mock()
            response.json.return_value = {"equipment": "eqA", "files": {"data.csv": 4}}

            def get_server(*_args, **_kwargs):
                if not connected.is_set():
                    raise requests.ConnectionError("offline")
                return response

            sent = Mock(return_value=False)
            watcher = CollectionWatcher(
                root,
                "eqA",
                state,
                "http://server",
                "key",
                0.1,
                prepare_collection_job,
                sent,
                pending_jobs,
                recover_local_state,
            )
            with (
                patch("recovery.requests.get", side_effect=get_server),
                patch("recovery.requests.post"),
                patch("watcher.report_pending_incidents"),
            ):
                watcher.start()
                try:

                    def captured():
                        with sqlite3.connect(state / "state.sqlite3") as db:
                            exists = db.execute(
                                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'"
                            ).fetchone()
                            return (
                                db.execute(
                                    "SELECT id, sequence FROM jobs ORDER BY rowid"
                                ).fetchall()
                                if exists
                                else []
                            )

                    first = wait_for(
                        lambda: captured() if len(captured()) == 1 else None
                    )
                    self.assertIsNone(first[0][1])
                    self.assertEqual((state / first[0][0]).read_bytes(), b"A")
                    source.write_bytes(b"B")
                    rows = wait_for(
                        lambda: captured() if len(captured()) == 2 else None
                    )
                    self.assertEqual([row[1] for row in rows], [None, None])
                    self.assertEqual(
                        [(state / row[0]).read_bytes() for row in rows], [b"A", b"B"]
                    )
                    sent.assert_not_called()
                    connected.set()
                    rows = wait_for(
                        lambda: (
                            captured() if [r[1] for r in captured()] == [5, 6] else None
                        )
                    )
                    wait_for(lambda: sent.call_count >= 2)
                    self.assertEqual([row[1] for row in rows], [5, 6])
                finally:
                    watcher.stop()

    def test_four_pending_jobs_do_not_prevent_fifth_http_status_check(self):
        seen = []
        seen_lock = threading.Lock()
        fifth = threading.Event()

        def get_status(url, **_kwargs):
            job = url.strip("/").split("/")[-1]
            with seen_lock:
                seen.append(job)
            if job == "job5":
                fifth.set()
            response = Mock(status_code=200)
            response.json.return_value = {
                "state": "ready" if job != "job5" else "complete"
            }
            return response

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root, state = base / "root", base / "state"
            root.mkdir()
            state.mkdir()
            with sqlite3.connect(state / "state.sqlite3") as db:
                db.execute(
                    "CREATE TABLE jobs (id TEXT PRIMARY KEY, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)"
                )
                for number in range(1, 6):
                    job = f"job{number}"
                    db.execute(
                        "INSERT INTO jobs VALUES (?, ?, ?, ?, ?)",
                        (job, "eqA", f"{job}.csv", 1, "hash"),
                    )
                    (state / job).write_bytes(b"data")
            watcher = CollectionWatcher(
                root,
                "eqA",
                state,
                "http://server",
                "key",
                0.1,
                prepare_collection_job,
                send_once,
                pending_jobs,
            )
            with (
                patch("watcher.report_pending_incidents"),
                patch("agent.requests.get", side_effect=get_status),
            ):
                watcher.start()
                try:
                    self.assertTrue(fifth.wait(5), f"조회된 작업: {seen}")
                    wait_for(lambda: not (state / "job5").exists())
                    for number in range(1, 5):
                        self.assertTrue((state / f"job{number}").exists())
                finally:
                    watcher.stop()

class AgentAuthenticationFailureTests(unittest.TestCase):
    def test_authentication_failure_keeps_snapshot_and_does_not_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "job").write_bytes(b"data")
            with sqlite3.connect(state / "state.sqlite3") as db:
                db.execute("CREATE TABLE jobs (id TEXT PRIMARY KEY, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)")
                db.execute("INSERT INTO jobs VALUES (?, ?, ?, ?, ?)", ("job", "eqA", "a.csv", 1, "hash"))
            response = requests.Response()
            response.status_code = 401
            with patch("agent.requests.get", return_value=response) as get, patch("agent.requests.post") as post:
                with self.assertRaises(requests.HTTPError):
                    send_once("job", state, "http://server", "key", 1)
            self.assertEqual(get.call_count, 1)
            post.assert_not_called()
            self.assertEqual((state / "job").read_bytes(), b"data")
            with sqlite3.connect(state / "state.sqlite3") as db:
                self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0], 1)
