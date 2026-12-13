import queue
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from watcher import CollectionWatcher

from agent import copy_snapshot, pending_jobs, prepare_collection_job


class WatcherTests(unittest.TestCase):
    def test_evicted_snapshot_with_unchanged_source_is_captured_again(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "root"
            root.mkdir()
            state = base / "state"
            (root / "data.csv").write_bytes(b"B")
            old = prepare_collection_job(root, "data.csv", "eqA", state)
            with sqlite3.connect(state / "state.sqlite3") as db:
                db.execute(
                    "INSERT INTO snapshot_losses (id, equipment, path, sequence, reason) VALUES (?, ?, ?, ?, ?)",
                    (old, "eqA", "data.csv", 1, "한도 제거"),
                )
                db.execute("DELETE FROM jobs WHERE id=?", (old,))
            (state / old).unlink()
            watcher = CollectionWatcher(
                root,
                "eqA",
                state,
                "http://server",
                "key",
                0,
                prepare_collection_job,
                Mock(),
                pending_jobs,
            )
            new, created, succeeded = watcher._capture("data.csv")
            self.assertTrue(created and succeeded)
            self.assertNotEqual(new, old)
            self.assertEqual((state / new).read_bytes(), b"B")

    def test_previous_upload_does_not_block_new_change_capture(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "root"
            root.mkdir()
            state = base / "state"
            source = root / "data.csv"
            source.write_bytes(b"A")
            first_upload = threading.Event()
            release_first = threading.Event()
            second_upload = threading.Event()

            def finish(job_id, state_dir, *_args):
                with sqlite3.connect(state_dir / "state.sqlite3") as db:
                    sequence = db.execute(
                        "SELECT sequence FROM jobs WHERE id=?", (job_id,)
                    ).fetchone()[0]
                if sequence == 1:
                    first_upload.set()
                    if not release_first.wait(timeout=5):
                        raise RuntimeError("테스트에서 첫 전송을 해제하지 않았습니다.")
                else:
                    second_upload.set()
                with sqlite3.connect(state_dir / "state.sqlite3") as db:
                    db.execute("DELETE FROM jobs WHERE id=?", (job_id,))
                (state_dir / job_id).unlink(missing_ok=True)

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
            watcher.start()
            try:
                self.assertTrue(first_upload.wait(timeout=5))
                source.write_bytes(b"B")
                self.assertTrue(second_upload.wait(timeout=5))
            finally:
                release_first.set()
                watcher.stop()

    def test_restart_resumes_pending_snapshot_without_duplicate_initial_collection(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "root"
            root.mkdir()
            state = base / "state"
            (root / "data.csv").write_bytes(b"B")
            job_id = prepare_collection_job(root, "data.csv", "eqA", state)
            received = queue.Queue()

            def finish(old_id, state_dir, *_args):
                with sqlite3.connect(state_dir / "state.sqlite3") as db:
                    db.execute("DELETE FROM jobs WHERE id=?", (old_id,))
                (state_dir / old_id).unlink(missing_ok=True)
                received.put(old_id)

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
            watcher.start()
            try:
                self.assertEqual(received.get(timeout=5), job_id)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    with sqlite3.connect(state / "state.sqlite3") as db:
                        status = db.execute(
                            "SELECT status, failures FROM initial_collection WHERE equipment='eqA'"
                        ).fetchone()
                    if status == ("finished", 0):
                        break
                    time.sleep(0.05)
                self.assertEqual(status, ("finished", 0))
                self.assertTrue(received.empty())
                with sqlite3.connect(state / "state.sqlite3") as db:
                    self.assertEqual(
                        db.execute("SELECT value FROM sequences").fetchone(), (1,)
                    )
            finally:
                watcher.stop()

    def test_first_copy_changed_during_read_is_discarded_and_retry_reads_current(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data.csv"
            source.write_bytes(b"old")
            snapshot = root / "snapshot"
            real_open = Path.open

            class ChangingReader:
                def __enter__(self):
                    self.reader = real_open(source, "rb")
                    return self

                def __exit__(self, *_args):
                    self.reader.close()

                def read(self, size):
                    data = self.reader.read(size)
                    if data:
                        source.write_bytes(b"newer content")
                    return data

            def open_file(path, *args, **kwargs):
                if path == source and args and args[0] == "rb":
                    return ChangingReader()
                return real_open(path, *args, **kwargs)

            with patch.object(Path, "open", open_file), self.assertRaises(RuntimeError):
                copy_snapshot(source, snapshot)
            self.assertFalse(snapshot.exists())
            copy_snapshot(source, snapshot)
            self.assertEqual(snapshot.read_bytes(), b"newer content")

    def test_initial_file_and_new_changes_are_collected_without_duplicate_jobs(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "equipment"
            root.mkdir()
            state = base / "state"
            original = root / "data.csv"
            original.write_bytes(b"A")
            received = queue.Queue()

            def finish(job_id, state_dir, *_args):
                with sqlite3.connect(state_dir / "state.sqlite3") as db:
                    row = db.execute(
                        "SELECT path, sequence FROM jobs WHERE id=?", (job_id,)
                    ).fetchone()
                    db.execute("DELETE FROM jobs WHERE id=?", (job_id,))
                content = (state_dir / job_id).read_bytes()
                (state_dir / job_id).unlink()
                received.put((row[0], row[1], content))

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
            watcher.start()
            try:
                self.assertEqual(received.get(timeout=5), ("data.csv", 1, b"A"))
                original.write_bytes(b"B")
                self.assertEqual(received.get(timeout=5), ("data.csv", 2, b"B"))
                original.write_bytes(b"B")
                self.assertEqual(received.get(timeout=5), ("data.csv", 3, b"B"))
                nested = root / "nested"
                nested.mkdir()
                (nested / "new.bin").write_bytes(b"C")
                self.assertEqual(received.get(timeout=5), ("nested/new.bin", 1, b"C"))
                time.sleep(0.5)
                self.assertTrue(received.empty())
            finally:
                watcher.stop()

    def test_first_read_retries_then_records_one_consistent_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "root"
            root.mkdir()
            (root / "data.csv").write_bytes(b"B")
            prepare = Mock(
                side_effect=[
                    RuntimeError("원본 변경"),
                    RuntimeError("원본 변경"),
                    "job-B",
                ]
            )
            watcher = CollectionWatcher(
                root,
                "eqA",
                base / "state",
                "http://server",
                "key",
                0,
                prepare,
                Mock(),
                lambda *_: [],
            )
            result = watcher._capture("data.csv")
            self.assertEqual(prepare.call_count, 3)
            self.assertEqual(result, ("job-B", True, True))

    def test_read_failure_is_recorded_and_other_files_can_continue(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "root"
            root.mkdir()
            state = base / "state"
            prepare = Mock(side_effect=[FileNotFoundError("읽기 전 삭제"), "job-good"])
            watcher = CollectionWatcher(
                root,
                "eqA",
                state,
                "http://server",
                "key",
                0,
                prepare,
                Mock(),
                lambda *_: [],
            )
            self.assertEqual(watcher._capture("gone.tmp"), (None, False, False))
            self.assertEqual(watcher._capture("good.csv"), ("job-good", True, True))
            with sqlite3.connect(state / "state.sqlite3") as db:
                self.assertEqual(
                    db.execute("SELECT path FROM capture_failures").fetchall(),
                    [("gone.tmp",)],
                )

    def test_initial_failure_is_reported_while_other_file_is_collected(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "root"
            root.mkdir()
            state = base / "state"
            (root / "bad.csv").write_bytes(b"bad")
            (root / "good.csv").write_bytes(b"good")

            def prepare(root_path, relative, equipment, state_dir):
                if relative == "bad.csv":
                    raise OSError("읽기 실패")
                return prepare_collection_job(root_path, relative, equipment, state_dir)

            def finish(job_id, state_dir, *_args):
                with sqlite3.connect(state_dir / "state.sqlite3") as db:
                    db.execute("DELETE FROM jobs WHERE id=?", (job_id,))
                (state_dir / job_id).unlink(missing_ok=True)

            watcher = CollectionWatcher(
                root,
                "eqA",
                state,
                "http://server",
                "key",
                0,
                prepare,
                finish,
                pending_jobs,
            )
            watcher.start()
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    with sqlite3.connect(state / "state.sqlite3") as db:
                        status = db.execute(
                            "SELECT status, failures FROM initial_collection WHERE equipment='eqA'"
                        ).fetchone()
                    if status == ("finished", 1):
                        break
                    time.sleep(0.05)
                self.assertEqual(status, ("finished", 1))
                with sqlite3.connect(state / "state.sqlite3") as db:
                    self.assertEqual(
                        db.execute("SELECT path FROM capture_failures").fetchall(),
                        [("bad.csv",)],
                    )
                    self.assertEqual(
                        db.execute("SELECT path FROM observed").fetchall(),
                        [("good.csv",)],
                    )
            finally:
                watcher.stop()
