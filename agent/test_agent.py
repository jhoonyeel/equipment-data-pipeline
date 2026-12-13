import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from agent import send


class StatusRecoveryTests(unittest.TestCase):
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
