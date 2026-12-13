import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from agent import send


class StatusRecoveryTests(unittest.TestCase):
    def test_missing_previous_copy_is_resent_before_successor_finishes(self):
        """서버가 빠진 순서를 알리면 같은 이전 작업을 전송한다."""
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                db.execute(
                    "CREATE TABLE jobs (id TEXT, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)"
                )
                db.executemany(
                    "INSERT INTO jobs VALUES (?, ?, ?, ?, ?)",
                    [
                        ("B", "eqA", "result.csv", 1, "b-hash"),
                        ("C", "eqA", "result.csv", 2, "c-hash"),
                    ],
                )
            (state_dir / "B").write_bytes(b"B")
            (state_dir / "C").write_bytes(b"C")
            waiting = Mock()
            waiting.json.return_value = {"state": "ready", "missing_sequence": 1}
            done = Mock()
            done.json.return_value = {"state": "complete"}
            with (
                patch("agent.requests.post", return_value=Mock()) as post,
                patch("agent.requests.get", side_effect=[waiting, done, done]),
                patch("agent.time.sleep"),
            ):
                send("C", state_dir, "http://server", "key", 0)
            self.assertEqual(
                [call.kwargs["headers"]["X-Job-Id"] for call in post.call_args_list],
                ["C", "B"],
            )
            self.assertFalse((state_dir / "B").exists())
            self.assertFalse((state_dir / "C").exists())

    def test_missing_previous_copy_is_reported(self):
        """이전 사본이 없을 때 서버에 순서 누락을 알린다."""
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                db.execute(
                    "CREATE TABLE jobs (id TEXT, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)"
                )
                db.execute(
                    "INSERT INTO jobs VALUES (?, ?, ?, ?, ?)",
                    ("C", "eqA", "result.csv", 2, "hash"),
                )
            (state_dir / "C").write_bytes(b"C")
            waiting = Mock()
            waiting.json.return_value = {"state": "ready", "missing_sequence": 1}
            done = Mock()
            done.json.return_value = {"state": "complete"}
            with (
                patch("agent.requests.post", return_value=Mock()) as post,
                patch("agent.requests.get", side_effect=[waiting, done]),
                patch("agent.time.sleep"),
            ):
                send("C", state_dir, "http://server", "key", 0)
            self.assertEqual(
                post.call_args_list[1].args[0], "http://server/api/jobs/C/skip-missing/"
            )
            self.assertEqual(post.call_args_list[1].kwargs["data"], {"sequence": 1})

    def test_connection_failure_keeps_copy_until_completion(self):
        """상태 조회 중 연결이 끊겨도 완료를 확인할 때까지 사본을 보관한다."""
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            job_id = "test-job"
            snapshot = state_dir / job_id
            snapshot.write_bytes(b"data")
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                db.execute(
                    "CREATE TABLE jobs (id TEXT, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)"
                )
                db.execute(
                    "INSERT INTO jobs VALUES (?, ?, ?, ?, ?)",
                    (job_id, "eqA", "result.csv", 1, "hash"),
                )

            accepted = Mock()
            completed = Mock()
            completed.json.return_value = {"state": "complete"}

            def status(*args, **kwargs):
                self.assertTrue(snapshot.exists())
                if status.calls == 0:
                    status.calls += 1
                    raise requests.ConnectionError("서버 연결 중단")
                return completed

            status.calls = 0
            with (
                patch("agent.requests.post", return_value=accepted),
                patch("agent.requests.get", side_effect=status),
                patch("agent.time.sleep") as sleep,
            ):
                send(job_id, state_dir, "http://server", "key", 2)

            sleep.assert_called_once_with(2)
            self.assertFalse(snapshot.exists())
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0
                )

    def test_server_error_retries_but_client_error_stops(self):
        """서버 오류는 재조회하고 인증 오류는 무한 재시도하지 않는다."""
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            job_id = "test-job"
            snapshot = state_dir / job_id
            snapshot.write_bytes(b"data")
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                db.execute(
                    "CREATE TABLE jobs (id TEXT, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)"
                )
                db.execute(
                    "INSERT INTO jobs VALUES (?, ?, ?, ?, ?)",
                    (job_id, "eqA", "result.csv", 1, "hash"),
                )
            unavailable = requests.Response()
            unavailable.status_code = 503
            unauthorized = requests.Response()
            unauthorized.status_code = 401
            with (
                patch("agent.requests.post", return_value=Mock()),
                patch("agent.requests.get", side_effect=[unavailable, unauthorized]),
                patch("agent.time.sleep") as sleep,
                self.assertRaises(requests.HTTPError),
            ):
                send(job_id, state_dir, "http://server", "key", 2)
            sleep.assert_called_once_with(2)
            self.assertTrue(snapshot.exists())


if __name__ == "__main__":
    unittest.main()
