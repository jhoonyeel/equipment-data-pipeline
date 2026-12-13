import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from agent import main, pending_jobs, send


class StatusRecoveryTests(unittest.TestCase):
    def test_missing_agent_snapshot_waits_for_server_recovery_and_clears_job(self):
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                db.execute(
                    "CREATE TABLE jobs (id TEXT, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)"
                )
                db.execute(
                    "INSERT INTO jobs VALUES (?, ?, ?, ?, ?)",
                    ("job", "eqA", "a.csv", 1, "hash"),
                )
            waiting = Mock()
            waiting.json.return_value = {"state": "failed", "server_recovery": True}
            done = Mock()
            done.json.return_value = {"state": "complete"}
            with (
                patch("agent.requests.post") as post,
                patch("agent.requests.get", side_effect=[waiting, done]),
                patch("agent.time.sleep"),
            ):
                send("job", state_dir, "http://server", "key", 0)
            post.assert_not_called()
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                self.assertEqual(
                    db.execute("SELECT count(*) FROM jobs").fetchone()[0], 0
                )

    def test_waits_for_server_version_recovery_before_removing_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            snapshot = state_dir / "job"
            snapshot.write_bytes(b"data")
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                db.execute(
                    "CREATE TABLE jobs (id TEXT, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)"
                )
                db.execute(
                    "INSERT INTO jobs VALUES (?, ?, ?, ?, ?)",
                    ("job", "eqA", "a.csv", 1, "hash"),
                )
            waiting = Mock()
            waiting.json.return_value = {"state": "failed", "server_recovery": True}
            done = Mock()
            done.json.return_value = {"state": "complete"}
            with (
                patch("agent.requests.post"),
                patch("agent.requests.get", side_effect=[waiting, done]),
                patch("agent.time.sleep") as sleep,
            ):
                send("job", state_dir, "http://server", "key", 2)
            sleep.assert_called_once_with(2)
            self.assertFalse(snapshot.exists())

    def test_pending_jobs_are_filtered_by_equipment(self):
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                db.execute(
                    "CREATE TABLE jobs (id TEXT, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)"
                )
                db.executemany(
                    "INSERT INTO jobs VALUES (?, ?, ?, ?, ?)",
                    [
                        ("B", "eqA", "a.csv", 1, "hash"),
                        ("X", "eqB", "a.csv", 1, "hash"),
                    ],
                )
            self.assertEqual(pending_jobs(state_dir, "eqA"), ["B"])

    def test_startup_resumes_previous_work_without_blocking_new_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            (state_dir / "B").write_bytes(b"B")
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                db.execute(
                    "CREATE TABLE jobs (id TEXT, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)"
                )
                db.execute(
                    "INSERT INTO jobs VALUES (?, ?, ?, ?, ?)",
                    ("B", "eqA", "a.csv", 1, "hash"),
                )
            previous_started = threading.Event()
            new_started = threading.Event()

            def fake_send(job_id, *_):
                if job_id == "B":
                    previous_started.set()
                    if not new_started.wait(timeout=3):
                        raise RuntimeError("새 작업이 시작되지 않았습니다.")
                else:
                    new_started.set()

            arguments = [
                "agent.py",
                "--root",
                directory,
                "--equipment",
                "eqA",
                "--file",
                "a.csv",
                "--state-dir",
                directory,
            ]
            with (
                patch("sys.argv", arguments),
                patch("agent.send", side_effect=fake_send),
                patch("agent.prepare_collection_job", return_value="C"),
                patch("recovery.recover_local_state"),
            ):
                main()
            self.assertTrue(previous_started.is_set())
            self.assertTrue(new_started.is_set())

    def test_initial_authentication_failure_is_not_retried(self):
        """최초 전송 인증 오류는 사본을 남기고 종료한다."""
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            snapshot = state_dir / "B"
            snapshot.write_bytes(b"data")
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                db.execute(
                    "CREATE TABLE jobs (id TEXT, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)"
                )
                db.execute(
                    "INSERT INTO jobs VALUES (?, ?, ?, ?, ?)",
                    ("B", "eqA", "a.csv", 1, "hash"),
                )
            unauthorized = requests.Response()
            unauthorized.status_code = 401
            with (
                patch("agent.requests.post", return_value=unauthorized) as post,
                patch("agent.requests.get") as get,
                self.assertRaises(requests.HTTPError),
            ):
                send("B", state_dir, "http://server", "key", 0)
            self.assertEqual(post.call_count, 1)
            get.assert_not_called()
            self.assertTrue(snapshot.exists())

    def test_initial_post_timeout_checks_status_before_resending(self):
        """POST 응답 유실 뒤 완료 상태를 확인하면 파일을 중복 전송하지 않는다."""
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            (state_dir / "B").write_bytes(b"data")
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                db.execute(
                    "CREATE TABLE jobs (id TEXT, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)"
                )
                db.execute(
                    "INSERT INTO jobs VALUES (?, ?, ?, ?, ?)",
                    ("B", "eqA", "a.csv", 1, "hash"),
                )
            status = Mock(status_code=200)
            status.json.return_value = {"state": "complete"}
            with (
                patch(
                    "agent.requests.post", side_effect=requests.Timeout("응답 유실")
                ) as post,
                patch("agent.requests.get", return_value=status),
            ):
                send("B", state_dir, "http://server", "key", 0)
            self.assertEqual(post.call_count, 1)
            self.assertFalse((state_dir / "B").exists())

    def test_initial_post_timeout_retries_missing_job_with_same_id(self):
        """서버에 없는 작업은 사본과 ID를 유지해 다시 전송한다."""
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            snapshot = state_dir / "B"
            snapshot.write_bytes(b"data")
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                db.execute(
                    "CREATE TABLE jobs (id TEXT, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)"
                )
                db.execute(
                    "INSERT INTO jobs VALUES (?, ?, ?, ?, ?)",
                    ("B", "eqA", "a.csv", 1, "hash"),
                )
            missing = Mock(status_code=404)
            complete = Mock(status_code=200)
            complete.json.return_value = {"state": "complete"}
            with (
                patch(
                    "agent.requests.post", side_effect=[requests.Timeout(), Mock()]
                ) as post,
                patch("agent.requests.get", side_effect=[missing, complete]),
                patch("agent.time.sleep") as sleep,
            ):
                send("B", state_dir, "http://server", "key", 2)
            self.assertEqual(
                [c.kwargs["headers"]["X-Job-Id"] for c in post.call_args_list],
                ["B", "B"],
            )
            sleep.assert_called_once_with(2)
            self.assertFalse(snapshot.exists())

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
