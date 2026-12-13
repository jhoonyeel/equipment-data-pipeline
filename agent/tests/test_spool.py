import sqlite3
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from spool import SpoolCapacityError, _quota_bytes, snapshot_lock

from agent import copy_snapshot, pending_jobs, prepare_collection_job, send


class SpoolTests(unittest.TestCase):
    def test_quota_uses_capacity_and_free_space_of_spool_filesystem(self):
        with patch("spool.shutil.disk_usage", return_value=(1000, 700, 300)):
            self.assertEqual(_quota_bytes(Path("/tmp"), 10, 10), (100, 200))
        with patch("spool.shutil.disk_usage", return_value=(1000, 950, 50)):
            self.assertEqual(_quota_bytes(Path("/tmp"), 10, 10), (100, -50))

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        base = Path(self.directory.name)
        self.root = base / "root"
        self.root.mkdir()
        self.state = base / "state"
        self.state.mkdir()
        with sqlite3.connect(self.state / "state.sqlite3") as db:
            db.execute(
                "CREATE TABLE jobs (id TEXT, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)"
            )
            db.execute(
                "CREATE TABLE sequences (equipment TEXT, path TEXT, value INTEGER, PRIMARY KEY(equipment, path))"
            )

    def add_snapshot(self, content):
        job_id = str(uuid.uuid4())
        (self.state / job_id).write_bytes(content)
        with sqlite3.connect(self.state / "state.sqlite3") as db:
            db.execute(
                "INSERT INTO jobs VALUES (?, ?, ?, ?, ?)",
                (job_id, "eqA", "old.csv", 1, "hash"),
            )
        return job_id

    def test_oldest_snapshot_is_recorded_and_evicted(self):
        old = self.add_snapshot(b"old1")
        newer = self.add_snapshot(b"old2")
        (self.root / "new.csv").write_bytes(b"new3")
        with patch("spool._quota_bytes", return_value=(10, 100)):
            new = prepare_collection_job(self.root, "new.csv", "eqA", self.state)
        self.assertFalse((self.state / old).exists())
        self.assertTrue((self.state / newer).exists())
        self.assertEqual((self.state / new).read_bytes(), b"new3")
        with sqlite3.connect(self.state / "state.sqlite3") as db:
            self.assertEqual(
                db.execute("SELECT id FROM snapshot_losses").fetchall(), [(old,)]
            )
            self.assertIsNone(
                db.execute("SELECT id FROM jobs WHERE id=?", (old,)).fetchone()
            )

    def test_active_snapshot_is_not_evicted(self):
        protected = self.add_snapshot(b"old1")
        replaceable = self.add_snapshot(b"old2")
        (self.root / "new.csv").write_bytes(b"new3")
        with (
            snapshot_lock(self.state, protected),
            patch("spool._quota_bytes", return_value=(10, 100)),
        ):
            prepare_collection_job(self.root, "new.csv", "eqA", self.state)
        self.assertTrue((self.state / protected).exists())
        self.assertFalse((self.state / replaceable).exists())

    def test_no_partial_eviction_when_protected_space_is_insufficient(self):
        protected = self.add_snapshot(b"old1")
        spare = self.add_snapshot(b"old2")
        (self.root / "new.csv").write_bytes(b"1234567")
        with (
            snapshot_lock(self.state, protected),
            patch("spool._quota_bytes", return_value=(10, 100)),
            self.assertRaises(SpoolCapacityError),
        ):
            prepare_collection_job(self.root, "new.csv", "eqA", self.state)
        self.assertTrue((self.state / protected).exists())
        self.assertTrue((self.state / spare).exists())

    def test_free_space_floor_can_trigger_eviction(self):
        old = self.add_snapshot(b"old1")
        (self.root / "new.csv").write_bytes(b"new3")
        with patch("spool._quota_bytes", return_value=(100, 1)):
            prepare_collection_job(self.root, "new.csv", "eqA", self.state)
        self.assertFalse((self.state / old).exists())

    def test_existing_free_space_deficit_is_restored_before_copy(self):
        old = self.add_snapshot(b"old1")
        (self.root / "new.csv").write_bytes(b"new")
        # 여유 공간이 보존 기준보다 2바이트 부족하므로 기존 4바이트만 지워도 부족하다.
        with (
            patch("spool._quota_bytes", return_value=(100, -2)),
            self.assertRaises(SpoolCapacityError),
        ):
            prepare_collection_job(self.root, "new.csv", "eqA", self.state)
        self.assertTrue((self.state / old).exists())

    def test_eviction_quarantine_is_restored_if_job_record_survived(self):
        old = self.add_snapshot(b"old1")
        quarantine = self.state / ".spool" / "evicted"
        quarantine.mkdir(parents=True)
        (self.state / old).replace(quarantine / old)
        (self.root / "new.csv").write_bytes(b"new")
        with patch("spool._quota_bytes", return_value=(100, 100)):
            prepare_collection_job(self.root, "new.csv", "eqA", self.state)
        self.assertEqual((self.state / old).read_bytes(), b"old1")
        self.assertFalse((quarantine / old).exists())

    def test_restart_restores_quarantined_pending_snapshot_before_discovery(self):
        old = self.add_snapshot(b"old1")
        quarantine = self.state / ".spool" / "evicted"
        quarantine.mkdir(parents=True)
        (self.state / old).replace(quarantine / old)
        self.assertEqual(pending_jobs(self.state, "eqA"), [old])
        self.assertEqual((self.state / old).read_bytes(), b"old1")

    def test_concurrent_snapshot_reservations_do_not_exceed_limit(self):
        (self.root / "first.csv").write_bytes(b"first1")
        (self.root / "second.csv").write_bytes(b"second")
        first_copy_started = threading.Event()
        release_first = threading.Event()

        def slow_copy(source, destination, **kwargs):
            first_copy_started.set()
            if not release_first.wait(timeout=3):
                raise RuntimeError("테스트에서 복사를 해제하지 않았습니다.")
            return copy_snapshot(source, destination, **kwargs)

        with (
            patch("spool._quota_bytes", return_value=(10, 100)),
            patch("agent.copy_snapshot", side_effect=slow_copy),
            ThreadPoolExecutor(max_workers=2) as executor,
        ):
            first = executor.submit(
                prepare_collection_job, self.root, "first.csv", "eqA", self.state
            )
            self.assertTrue(first_copy_started.wait(timeout=3))
            try:
                with self.assertRaises(SpoolCapacityError):
                    prepare_collection_job(self.root, "second.csv", "eqA", self.state)
            finally:
                release_first.set()
            self.assertEqual(
                (self.state / first.result(timeout=3)).read_bytes(), b"first1"
            )

    def test_inflight_upload_protects_snapshot_from_eviction(self):
        old = self.add_snapshot(b"old1")
        (self.root / "new.csv").write_bytes(b"1234567")
        uploading = threading.Event()
        finish_upload = threading.Event()

        def blocked_post(*_args, **_kwargs):
            uploading.set()
            if not finish_upload.wait(timeout=3):
                raise RuntimeError("테스트에서 전송을 해제하지 않았습니다.")
            return Mock()

        complete = Mock()
        complete.json.return_value = {"state": "complete"}
        with (
            patch("agent.requests.post", side_effect=blocked_post),
            patch("agent.requests.get", return_value=complete),
            patch("spool._quota_bytes", return_value=(10, 100)),
            ThreadPoolExecutor(max_workers=1) as executor,
        ):
            upload = executor.submit(send, old, self.state, "http://server", "key", 0)
            self.assertTrue(uploading.wait(timeout=3))
            try:
                with self.assertRaises(SpoolCapacityError):
                    prepare_collection_job(self.root, "new.csv", "eqA", self.state)
                self.assertTrue((self.state / old).exists())
            finally:
                finish_upload.set()
            upload.result(timeout=3)
