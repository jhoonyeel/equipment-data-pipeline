"""장비 폴더를 감시하고 파일 확보와 전송을 별도로 수행한다."""

import errno
import hashlib
import logging
import os
import queue
import sqlite3
import threading
import time
from collections import deque
from pathlib import Path

import requests

from incidents import report_pending_incidents
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from agent import prepare_deletion_job

logger = logging.getLogger(__name__)


def _fingerprint(path):
    info = path.stat()
    return info.st_size, info.st_mtime_ns, info.st_ino


def _already_observed(root, relative, equipment, state_dir):
    database = state_dir / "state.sqlite3"
    if not database.is_file():
        return False, None
    with sqlite3.connect(database) as db:
        has_observed = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='observed'"
        ).fetchone()
        if not has_observed:
            return False, None
        columns = {row[1] for row in db.execute("PRAGMA table_info(observed)")}
        if not {"source_size", "source_mtime_ns", "source_ino"} <= columns:
            return False, None
        previous = db.execute(
            "SELECT sha256, job_id, source_size, source_mtime_ns, source_ino FROM observed WHERE equipment=? AND path=?",
            (equipment, relative),
        ).fetchone()
        if not previous:
            return False, None
        has_losses = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='snapshot_losses'"
        ).fetchone()
        if (
            has_losses
            and db.execute(
                "SELECT 1 FROM snapshot_losses WHERE id=?", (previous[1],)
            ).fetchone()
        ):
            return False, None
        pending = db.execute("SELECT 1 FROM jobs WHERE id=?", (previous[1],)).fetchone()
    source = root / relative
    before = _fingerprint(source)
    if before != tuple(previous[2:]):
        return False, None
    digest = hashlib.sha256()
    with source.open("rb") as reader:
        for chunk in iter(lambda: reader.read(1024 * 1024), b""):
            digest.update(chunk)
    if _fingerprint(source) != before:
        raise RuntimeError("중복 확인 중 원본이 변경됐습니다.")
    return digest.hexdigest() == previous[0], previous[1] if pending else None


class _Events(FileSystemEventHandler):
    def __init__(self, watcher):
        self.watcher = watcher

    def on_created(self, event):
        self.watcher.discover(event.src_path, event.is_directory, created=True)

    def on_modified(self, event):
        if not event.is_directory:
            self.watcher.discover(event.src_path, False)

    def on_moved(self, event):
        self.watcher.deleted(event.src_path, event.is_directory)
        self.watcher.discover(event.dest_path, event.is_directory, created=True)

    def on_deleted(self, event):
        self.watcher.deleted(event.src_path, event.is_directory)


class CollectionWatcher:
    """감지는 계속하면서 경로별 사본 확보와 파일 전송을 분리한다."""

    def __init__(
        self,
        root,
        equipment,
        state_dir,
        server,
        key,
        interval,
        prepare,
        send,
        pending,
        recover=None,
    ):
        self.root = root.resolve()
        self.equipment = equipment
        self.state_dir = state_dir.resolve()
        self.server = server
        self.key = key
        self.interval = interval
        self.prepare = prepare
        self.send = send
        self.pending = pending
        self.recover = recover
        self.capture_queue = queue.Queue()
        self.send_queue = queue.Queue()
        self.lock = threading.Lock()
        self.queued = set()
        self.processing = set()
        self.path_events = {}
        self.read_retries = {}
        self.send_retries = {}
        self.recovery_complete = threading.Event()
        self.read_retry_interval = float(
            os.environ.get("READ_RETRY_INTERVAL_SECONDS", "30")
        )
        self.stopping = threading.Event()
        self.observer = Observer()
        self.threads = []
        self.initial_pending = set()
        self.initial_jobs = {}
        self.initial_failures = set()
        self.initial_scan_done = False
        self.initial_finished = False
        self.initial_started = time.monotonic()
        self.initial_timeout = int(
            os.environ.get("INITIAL_COLLECTION_TIMEOUT_SECONDS", "300")
        )

    def discover(self, name, is_directory=False, initial=False, created=False):
        path = Path(name)
        if is_directory:
            if path.is_symlink() or not path.is_dir():
                return
            for child in path.rglob("*"):
                if child.is_file():
                    self.discover(child, initial=initial, created=created)
            return
        try:
            resolved = path.resolve(strict=False)
            if not resolved.is_relative_to(self.root) or resolved.is_relative_to(
                self.state_dir
            ):
                return
            relative = resolved.relative_to(self.root).as_posix()
        except (OSError, ValueError):
            return
        with self.lock:
            if initial and not self.initial_finished:
                self.initial_pending.add(relative)
            self._queue_event(relative, "create" if created else "capture")

    def _queue_event(self, relative, kind):
        events = self.path_events.setdefault(relative, deque())
        if not events or events[-1] != kind:
            events.append(kind)
        if relative not in self.processing and relative not in self.queued:
            self.queued.add(relative)
            self.capture_queue.put(relative)

    def deleted(self, name, is_directory=False):
        try:
            path = Path(name).resolve(strict=False)
            if not path.is_relative_to(self.root) or path.is_relative_to(
                self.state_dir
            ):
                return
            relative = path.relative_to(self.root).as_posix()
        except (OSError, ValueError):
            return
        if is_directory:
            database = self.state_dir / "state.sqlite3"
            known = []
            if database.exists():
                with sqlite3.connect(database) as db:
                    if db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='observed'"
                    ).fetchone():
                        known = [
                            row[0]
                            for row in db.execute(
                                "SELECT path FROM observed WHERE equipment=?",
                                (self.equipment,),
                            )
                        ]
            with self.lock:
                known.extend(self.path_events)
                for child in set(known):
                    if child.startswith(relative + "/"):
                        self._queue_event(child, "delete")
            return
        with self.lock:
            self.read_retries.pop(relative, None)
            self._queue_event(relative, "delete")

    def _record_failure(self, relative, error):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.state_dir / "state.sqlite3") as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS capture_failures (equipment TEXT, path TEXT, error TEXT, recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            db.execute(
                "INSERT INTO capture_failures (equipment, path, error) VALUES (?, ?, ?)",
                (self.equipment, relative, str(error)),
            )
        logger.warning("파일 확보 실패: %s (%s)", relative, error)

    def _capture(self, relative, event_kind="auto"):
        for attempt in range(3):
            try:
                unchanged, pending_job = _already_observed(
                    self.root, relative, self.equipment, self.state_dir
                )
                if unchanged:
                    with self.lock:
                        self.read_retries.pop(relative, None)
                    return pending_job, False, True
                arguments = (self.root, relative, self.equipment, self.state_dir)
                job_id = (
                    self.prepare(*arguments)
                    if event_kind == "auto"
                    else self.prepare(*arguments, event_kind)
                )
                with self.lock:
                    self.read_retries.pop(relative, None)
                return job_id, True, True
            except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                if isinstance(exc, FileNotFoundError) or attempt == 2:
                    self._record_failure(relative, exc)
                    if not isinstance(exc, FileNotFoundError):
                        with self.lock:
                            self.read_retries[relative] = (
                                time.monotonic() + self.read_retry_interval
                            )
                    return None, False, False
                if self.stopping.wait(0.2):
                    return None, False, False

    def _finish_initial(self, relative, failed):
        if relative in self.initial_pending:
            self.initial_pending.remove(relative)
            if failed:
                self.initial_failures.add(relative)

    def _initial_monitor(self):
        while not self.stopping.wait(0.2):
            with self.lock:
                if not self.initial_scan_done or self.initial_finished:
                    continue
                timed_out = (
                    time.monotonic() - self.initial_started >= self.initial_timeout
                )
                if self.initial_pending and not timed_out:
                    continue
                self.initial_failures.update(self.initial_pending)
                self.initial_pending.clear()
                self.initial_finished = True
                failed = len(self.initial_failures)
            with sqlite3.connect(self.state_dir / "state.sqlite3") as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS initial_collection (equipment TEXT PRIMARY KEY, status TEXT, failures INTEGER)"
                )
                db.execute(
                    "INSERT INTO initial_collection VALUES (?, 'finished', ?) ON CONFLICT(equipment) DO UPDATE SET status=excluded.status, failures=excluded.failures",
                    (self.equipment, failed),
                )
            print(f"초기 수집 종료 — {failed}개 실패", flush=True)
            return

    def _capture_worker(self):
        while not self.stopping.is_set():
            try:
                relative = self.capture_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            with self.lock:
                self.queued.discard(relative)
                self.processing.add(relative)
                kind = self.path_events[relative].popleft()
            try:
                if kind == "delete":
                    job_id = prepare_deletion_job(
                        relative, self.equipment, self.state_dir
                    )
                    if job_id and self.recovery_complete.is_set():
                        self.send_queue.put(job_id)
                    continue
                if kind == "create" and (self.state_dir / "state.sqlite3").exists():
                    with sqlite3.connect(self.state_dir / "state.sqlite3") as db:
                        if db.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='deleted_paths'"
                        ).fetchone():
                            db.execute(
                                "DELETE FROM deleted_paths WHERE equipment=? AND path=?",
                                (self.equipment, relative),
                            )
                job_id, created, succeeded = self._capture(
                    relative, "created" if kind == "create" else "auto"
                )
                if kind == "create" and not succeeded:
                    try:
                        (self.root / relative).stat()
                    except FileNotFoundError:
                        observed_job = prepare_deletion_job(
                            relative, self.equipment, self.state_dir, "create_missing"
                        )
                        if observed_job and self.recovery_complete.is_set():
                            self.send_queue.put(observed_job)
                with self.lock:
                    if relative in self.initial_pending:
                        pending = created
                        if job_id and not created:
                            with sqlite3.connect(
                                self.state_dir / "state.sqlite3"
                            ) as db:
                                pending = bool(
                                    db.execute(
                                        "SELECT 1 FROM jobs WHERE id=?", (job_id,)
                                    ).fetchone()
                                )
                        if job_id and pending:
                            self.initial_jobs.setdefault(job_id, set()).add(relative)
                        else:
                            self._finish_initial(relative, not succeeded)
                    if created and self.recovery_complete.is_set():
                        self.send_queue.put(job_id)
            except Exception:
                logger.exception("파일 수집 처리 중 오류: %s", relative)
                with self.lock:
                    self._finish_initial(relative, True)
            finally:
                with self.lock:
                    self.processing.discard(relative)
                    if self.path_events[relative]:
                        self.queued.add(relative)
                        self.capture_queue.put(relative)
                    else:
                        del self.path_events[relative]
                self.capture_queue.task_done()

    def _send_worker(self):
        while not self.stopping.is_set():
            try:
                job_id = self.send_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            finished = False
            failed = False
            try:
                result = self.send(
                    job_id, self.state_dir, self.server, self.key, self.interval
                )
                if result is False:
                    with self.lock:
                        self.send_retries[job_id] = time.monotonic() + max(
                            0.1, self.interval
                        )
                    continue
                finished = True
                with sqlite3.connect(self.state_dir / "state.sqlite3") as db:
                    failed = bool(
                        db.execute(
                            "SELECT 1 FROM jobs WHERE id=?", (job_id,)
                        ).fetchone()
                    )
            except FileNotFoundError:
                finished = True
                self._record_missing_snapshot(job_id)
                logger.warning("전송할 Agent 사본이 없습니다: %s", job_id)
                failed = True
            except Exception:
                finished = True
                logger.exception("작업 전송 실패: %s", job_id)
                failed = True
            finally:
                if finished:
                    with self.lock:
                        self.send_retries.pop(job_id, None)
                        for relative in self.initial_jobs.pop(job_id, set()):
                            self._finish_initial(relative, failed)
                self.send_queue.task_done()

    def _retry_send_worker(self):
        while not self.stopping.wait(min(1.0, max(0.1, self.interval))):
            now = time.monotonic()
            with self.lock:
                ready = [
                    job
                    for job, deadline in self.send_retries.items()
                    if deadline <= now
                ]
                for job in ready:
                    del self.send_retries[job]
            for job in ready:
                self.send_queue.put(job)

    def _record_missing_snapshot(self, job_id):
        with sqlite3.connect(self.state_dir / "state.sqlite3") as db:
            db.execute(
                "INSERT OR IGNORE INTO snapshot_losses (id, equipment, path, sequence, reason) SELECT id, equipment, path, sequence, ? FROM jobs WHERE id=?",
                ("Agent 사본을 찾을 수 없습니다.", job_id),
            )

    def _report_worker(self):
        while not self.stopping.is_set():
            try:
                report_pending_incidents(
                    self.state_dir, self.equipment, self.server, self.key
                )
            except requests.HTTPError as exc:
                if exc.response is not None and exc.response.status_code in (401, 403):
                    logger.error("Agent 인증 실패로 오류 기록 전송을 중단합니다. 기록은 보존됩니다.")
                    return
                logger.warning("Agent 오류 기록 전달을 재시도합니다.", exc_info=True)
            except Exception:
                logger.warning("Agent 오류 기록 전달을 재시도합니다.", exc_info=True)
            self.stopping.wait(max(1, self.interval))

    def _local_status_counts(self):
        """서버 작업과 중복될 수 있는 Agent 로컬 작업·실패를 따로 집계한다."""
        with sqlite3.connect(self.state_dir / "state.sqlite3") as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            pending = db.execute("SELECT COUNT(*) FROM jobs WHERE equipment=?", (self.equipment,)).fetchone()[0] if "jobs" in tables else 0
            failures = sum(
                db.execute(f"SELECT COUNT(*) FROM {table} WHERE equipment=?", (self.equipment,)).fetchone()[0]
                for table in ("capture_failures", "snapshot_losses") if table in tables
            )
        with self.lock:
            retrying = len(self.send_retries)
        return {"local_pending": pending, "local_retrying": retrying, "local_failures": failures}

    def _heartbeat_worker(self):
        while not self.stopping.is_set():
            try:
                with sqlite3.connect(self.state_dir / "state.sqlite3") as db:
                    row = db.execute("SELECT status, failures FROM initial_collection WHERE equipment=?", (self.equipment,)).fetchone()
                activity = "collecting" if row and row[0] == "collecting" else "watching"
                if not self.recovery_complete.is_set():
                    activity = "recovering"
                if not self.observer.is_alive():
                    activity = "error"
                payload = {"activity": activity, "initial_failures": row[1] if row else 0, **self._local_status_counts()}
                response = requests.post(f"{self.server}/api/agent/heartbeat/", headers={"X-Agent-Key": self.key, "X-Equipment-Id": self.equipment}, json=payload, timeout=2)
                response.raise_for_status()
            except requests.HTTPError as exc:
                if exc.response is not None and exc.response.status_code in (401, 403):
                    logger.error("Agent 상태 보고 인증 실패")
                    return
            except (requests.RequestException, sqlite3.Error):
                logger.warning("Agent 상태 보고 실패")
            self.stopping.wait(15)

    def _retry_read_worker(self):
        while not self.stopping.wait(min(1.0, max(0.05, self.read_retry_interval))):
            now = time.monotonic()
            with self.lock:
                ready = [
                    path
                    for path, deadline in self.read_retries.items()
                    if deadline <= now
                ]
                for path in ready:
                    del self.read_retries[path]
            for relative in ready:
                self.discover(self.root / relative)

    def _reconcile_deleted(self):
        database = self.state_dir / "state.sqlite3"
        with sqlite3.connect(database) as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='observed'"
            ).fetchone():
                return
            paths = [
                row[0]
                for row in db.execute(
                    "SELECT path FROM observed WHERE equipment=?", (self.equipment,)
                )
            ]
        for relative in paths:
            try:
                (self.root / relative).stat()
            except OSError as exc:
                if exc.errno != errno.ENOENT or not self.root.is_dir():
                    logger.warning(
                        "경로를 확인하지 못해 삭제를 확정하지 않습니다: %s", relative
                    )
                    continue
                job_id = prepare_deletion_job(relative, self.equipment, self.state_dir)
                if job_id and self.recovery_complete.is_set():
                    self.send_queue.put(job_id)

    def _enqueue_pending(self):
        for job_id in self.pending(self.state_dir, self.equipment):
            with sqlite3.connect(self.state_dir / "state.sqlite3") as db:
                columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
                kind = db.execute(
                    "SELECT "
                    + ("kind" if "kind" in columns else "'content'")
                    + " FROM jobs WHERE id=?",
                    (job_id,),
                ).fetchone()
            if (
                kind
                and kind[0] == "content"
                and not (self.state_dir / job_id).is_file()
            ):
                self._record_missing_snapshot(job_id)
            self.send_queue.put(job_id)

    def _recover_worker(self):
        try:
            recovered = self.recover(
                self.state_dir,
                self.equipment,
                self.server,
                self.key,
                self.interval,
                stop_event=self.stopping,
            )
            if recovered is False:
                return
            self.recovery_complete.set()
            self._enqueue_pending()
        except Exception:
            logger.exception(
                "서버 기준 순서를 복구하지 못했습니다. 사본 확보는 계속합니다."
            )

    def start(self):
        if not self.root.is_dir():
            raise ValueError("감시할 장비 디렉토리가 존재하지 않습니다.")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if self.recover:
            from recovery import begin_local_recovery

            recovery_pending = begin_local_recovery(self.state_dir, self.equipment)
        else:
            recovery_pending = False
        if not recovery_pending:
            self.recovery_complete.set()
        self.observer.schedule(_Events(self), str(self.root), recursive=True)
        self.observer.start()
        with sqlite3.connect(self.state_dir / "state.sqlite3") as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS initial_collection (equipment TEXT PRIMARY KEY, status TEXT, failures INTEGER)"
            )
            db.execute(
                "INSERT INTO initial_collection VALUES (?, 'collecting', 0) ON CONFLICT(equipment) DO UPDATE SET status=excluded.status, failures=excluded.failures",
                (self.equipment,),
            )
        try:
            self._reconcile_deleted()
            for target, count in (
                (self._capture_worker, 2),
                (self._send_worker, 4),
                (self._initial_monitor, 1),
                (self._report_worker, 1),
                (self._heartbeat_worker, 1),
                (self._retry_read_worker, 1),
                (self._retry_send_worker, 1),
            ):
                for _ in range(count):
                    thread = threading.Thread(target=target, daemon=True)
                    thread.start()
                    self.threads.append(thread)
            if recovery_pending:
                thread = threading.Thread(target=self._recover_worker, daemon=True)
                thread.start()
                self.threads.append(thread)
            else:
                self._enqueue_pending()
            self.discover(self.root, True, initial=True)
            with self.lock:
                self.initial_scan_done = True
        except Exception:
            self.stop()
            raise

    def stop(self):
        self.stopping.set()
        self.observer.stop()
        self.observer.join()
        for thread in self.threads:
            thread.join(timeout=1)


def watch_directory(
    root, equipment, state_dir, server, key, interval, prepare, send, pending
):
    from recovery import recover_local_state

    watcher = CollectionWatcher(
        root,
        equipment,
        state_dir,
        server,
        key,
        interval,
        prepare,
        send,
        pending,
        recover_local_state,
    )
    watcher.start()
    print(f"감시 시작: {root} ({equipment})", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("감시 종료", flush=True)
    finally:
        watcher.stop()
