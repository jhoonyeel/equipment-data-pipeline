"""파일 하나를 전송하고 서버의 저장 완료 확인까지 로컬 사본을 보관한다."""

import argparse
import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
import weakref
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

import requests
from spool import recover_spool, reserve_snapshot, snapshot_lock

_job_locks = weakref.WeakValueDictionary()
_job_locks_guard = threading.Lock()


def allocate_sequence(db, equipment, relative):
    """서버 기준 순서를 복구하기 전에는 로컬 확보 순서만 남긴다."""
    has_state = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='recovery_state'"
    ).fetchone()
    if has_state:
        state = db.execute(
            "SELECT ready FROM recovery_state WHERE equipment=?", (equipment,)
        ).fetchone()
        if state and not state[0]:
            return None
    row = db.execute(
        "SELECT value FROM sequences WHERE equipment=? AND path=?",
        (equipment, relative),
    ).fetchone()
    sequence = (row[0] if row else 0) + 1
    db.execute(
        "INSERT INTO sequences VALUES (?, ?, ?) ON CONFLICT(equipment, path) DO UPDATE SET value=excluded.value",
        (equipment, relative, sequence),
    )
    return sequence


def copy_snapshot(source: Path, destination: Path, *, max_bytes=None):
    """원본을 읽어 사본을 만들고 읽는 동안 변경이 의심되면 사본을 버린다."""
    before = source.stat()
    created = False
    try:
        with source.open("rb") as reader, destination.open("xb") as writer:
            created = True
            copied = 0
            while chunk := reader.read(1024 * 1024):
                copied += len(chunk)
                if max_bytes is not None and copied > max_bytes:
                    raise RuntimeError("파일이 복사 중 커져 예약 공간을 초과했습니다.")
                writer.write(chunk)
        after = source.stat()
        if (before.st_size, before.st_mtime_ns, before.st_ino) != (
            after.st_size,
            after.st_mtime_ns,
            after.st_ino,
        ):
            raise RuntimeError(
                "파일을 읽는 동안 내용이 변경됐습니다. 나중에 다시 시도하세요."
            )
        return before.st_size, before.st_mtime_ns, before.st_ino
    except Exception:
        if created:
            destination.unlink(missing_ok=True)
        raise


def prepare_collection_job(root, relative, equipment, state_dir, event_kind="auto"):
    """파일 사본과 전송 작업 정보를 준비한다.

    1. 파일이 장비 디렉토리 안에 있는지 확인한다.
    2. 원본을 읽어 로컬 사본을 만들고 읽는 동안의 변경을 확인한다.
    3. 사본의 해시를 계산한다.
    4. 작업 ID와 파일별 순서 번호를 만들어 경로·해시와 함께 기록한다.
    5. 작업 ID를 반환한다.
    """
    source = (root / relative).resolve(strict=True)
    if not source.is_relative_to(root) or not source.is_file():
        raise ValueError("파일은 장비 디렉토리 안에 있어야 합니다.")
    relative = source.relative_to(root).as_posix()
    state_dir.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(state_dir / "state.sqlite3") as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS sequences (equipment TEXT, path TEXT, value INTEGER, PRIMARY KEY(equipment, path))"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS observed (equipment TEXT, path TEXT, sha256 TEXT, job_id TEXT, PRIMARY KEY(equipment, path))"
        )
        db.execute("BEGIN IMMEDIATE")
        job_columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
        if "event_kind" not in job_columns:
            db.execute(
                "ALTER TABLE jobs ADD COLUMN event_kind TEXT NOT NULL DEFAULT 'auto'"
            )
        columns = {row[1] for row in db.execute("PRAGMA table_info(observed)")}
        for column in ("source_size", "source_mtime_ns", "source_ino"):
            if column not in columns:
                db.execute(f"ALTER TABLE observed ADD COLUMN {column} INTEGER")
        db.commit()
        job_id = str(uuid.uuid4())
        copy = state_dir / job_id
        copied = False
        try:
            size = source.stat().st_size
            with reserve_snapshot(
                state_dir,
                job_id,
                size,
                percent=int(os.environ.get("AGENT_SPOOL_PERCENT", "10")),
                reserve_percent=int(os.environ.get("AGENT_MIN_FREE_PERCENT", "10")),
            ):
                fingerprint = copy_snapshot(source, copy, max_bytes=size)
                copied = True
                digest = hashlib.sha256()
                with copy.open("rb") as reader:
                    for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                        digest.update(chunk)
                # 같은 파일의 동시 수집이 같은 순서 번호를 할당하지 않도록 한다.
                db.execute("BEGIN IMMEDIATE")
                sequence = allocate_sequence(db, equipment, relative)
                db.execute(
                    "INSERT INTO jobs (id, equipment, path, sequence, sha256, event_kind) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        job_id,
                        equipment,
                        relative,
                        sequence,
                        digest.hexdigest(),
                        event_kind,
                    ),
                )
                db.execute(
                    "INSERT INTO observed (equipment, path, sha256, job_id, source_size, source_mtime_ns, source_ino) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(equipment, path) DO UPDATE SET sha256=excluded.sha256, job_id=excluded.job_id, source_size=excluded.source_size, source_mtime_ns=excluded.source_mtime_ns, source_ino=excluded.source_ino",
                    (equipment, relative, digest.hexdigest(), job_id, *fingerprint),
                )
                db.execute(
                    "CREATE TABLE IF NOT EXISTS deleted_paths (equipment TEXT, path TEXT, PRIMARY KEY(equipment, path))"
                )
                db.execute(
                    "DELETE FROM deleted_paths WHERE equipment=? AND path=?",
                    (equipment, relative),
                )
                db.commit()
        except Exception:
            db.rollback()
            if (
                copied
                and not db.execute(
                    "SELECT 1 FROM jobs WHERE id=?", (job_id,)
                ).fetchone()
            ):
                copy.unlink(missing_ok=True)
            raise
    return job_id


def prepare_deletion_job(relative, equipment, state_dir, kind="delete"):
    """내용을 확보하지 못한 생성 또는 삭제를 파일별 순서에 기록한다."""
    if kind not in ("delete", "create_missing"):
        raise ValueError("파일 이벤트 종류가 올바르지 않습니다.")
    with sqlite3.connect(state_dir / "state.sqlite3") as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS sequences (equipment TEXT, path TEXT, value INTEGER, PRIMARY KEY(equipment, path))"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, equipment TEXT, path TEXT, sequence INTEGER, sha256 TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS observed (equipment TEXT, path TEXT, sha256 TEXT, job_id TEXT, PRIMARY KEY(equipment, path))"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS deleted_paths (equipment TEXT, path TEXT, PRIMARY KEY(equipment, path))"
        )
        columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
        if "kind" not in columns:
            db.execute(
                "ALTER TABLE jobs ADD COLUMN kind TEXT NOT NULL DEFAULT 'content'"
            )
        deleted = db.execute(
            "SELECT 1 FROM deleted_paths WHERE equipment=? AND path=?",
            (equipment, relative),
        ).fetchone()
        if deleted and kind == "delete":
            return None
        sequence = allocate_sequence(db, equipment, relative)
        job_id = str(uuid.uuid4())
        db.execute(
            "INSERT INTO jobs (id,equipment,path,sequence,sha256,kind) VALUES (?,?,?,?,?,?)",
            (job_id, equipment, relative, sequence, "", kind),
        )
        if kind == "delete":
            db.execute(
                "DELETE FROM observed WHERE equipment=? AND path=?",
                (equipment, relative),
            )
            db.execute("INSERT INTO deleted_paths VALUES (?, ?)", (equipment, relative))
        return job_id


def send(job_id, state_dir, server, key, interval):
    """같은 Agent 프로세스에서 동일 사본을 중복 전송·정리하지 않는다."""
    lock_key = (str(state_dir.resolve()), job_id)
    with _job_locks_guard:
        lock = _job_locks.get(lock_key)
        if lock is None:
            lock = threading.RLock()
            _job_locks[lock_key] = lock
    with lock:
        return _send(job_id, state_dir, server, key, interval)


def send_once(job_id, state_dir, server, key, interval):
    """한 번만 접수·조회하고 대기 중이면 작업자를 반환한다."""
    lock_key = (str(state_dir.resolve()), job_id)
    with _job_locks_guard:
        lock = _job_locks.get(lock_key)
        if lock is None:
            lock = threading.RLock()
            _job_locks[lock_key] = lock
    if not lock.acquire(blocking=False):
        return False
    try:
        return _send_once(job_id, state_dir, server, key, interval)
    finally:
        lock.release()


def _send_once(job_id, state_dir, server, key, interval):
    with sqlite3.connect(state_dir / "state.sqlite3") as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
        row = db.execute(
            "SELECT equipment, path, sequence, sha256"
            + (", kind" if "kind" in columns else ", 'content'")
            + (", event_kind" if "event_kind" in columns else ", 'auto'")
            + " FROM jobs WHERE id=?",
            (job_id,),
        ).fetchone()
    if not row:
        return True
    equipment, relative, sequence, sha256, kind, event_kind = row
    if sequence is None:
        return False
    headers = {
        "X-Agent-Key": key,
        "X-Job-Id": job_id,
        "X-Equipment-Id": equipment,
        "X-Relative-Path": quote(relative, safe="/"),
        "X-Sequence": str(sequence),
        "X-SHA256": sha256,
        "X-Event-Kind": event_kind,
    }

    def post():
        if kind != "content":
            return requests.post(
                f"{server}/api/file-events/",
                headers={"X-Agent-Key": key, "X-Equipment-Id": equipment},
                json={
                    "id": job_id,
                    "equipment": equipment,
                    "path": relative,
                    "sequence": sequence,
                    "kind": kind,
                },
                timeout=30,
            )
        with (
            snapshot_lock(state_dir, job_id),
            (state_dir / job_id).open("rb") as payload,
        ):
            return requests.post(
                f"{server}/api/jobs/",
                headers=headers,
                files={"file": ("snapshot", payload)},
                timeout=30,
            )

    try:
        response = requests.get(
            f"{server}/api/jobs/{job_id}/", headers={"X-Agent-Key": key, "X-Equipment-Id": equipment}, timeout=10
        )
        if response.status_code == 404:
            response = post()
        response.raise_for_status()
        result = response.json()
        missing_sequence = result.get("missing_sequence")
        if missing_sequence is not None:
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                previous = db.execute(
                    "SELECT id"
                    + (", kind" if "kind" in columns else ", 'content'")
                    + " FROM jobs WHERE equipment=? AND path=? AND sequence=?",
                    (equipment, relative, missing_sequence),
                ).fetchone()
            if previous and (
                previous[1] != "content" or (state_dir / previous[0]).is_file()
            ):
                send_once(previous[0], state_dir, server, key, interval)
            else:
                response = requests.post(
                    f"{server}/api/jobs/{job_id}/skip-missing/",
                    headers={"X-Agent-Key": key, "X-Equipment-Id": equipment},
                    data={"sequence": missing_sequence},
                    timeout=10,
                )
                response.raise_for_status()
        if result["state"] == "complete":
            (state_dir / job_id).unlink(missing_ok=True)
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                db.execute("DELETE FROM jobs WHERE id=?", (job_id,))
            return True
        if result["state"] == "skipped":
            return True
        if result["state"] == "lost":
            raise RuntimeError("서버에서 수집 내용의 손실을 확인했습니다.")
        if result["state"] == "failed":
            if result.get("server_recovery"):
                return False
            if result.get("retransmit") and (state_dir / job_id).is_file():
                response = post()
                response.raise_for_status()
                return False
            raise RuntimeError("서버 처리에 실패했습니다. 로컬 사본은 보관됩니다.")
        return False
    except requests.RequestException as exc:
        if (
            isinstance(exc, requests.HTTPError)
            and exc.response is not None
            and exc.response.status_code < 500
            and exc.response.status_code not in (408, 429)
        ):
            raise
        return False


def _send(job_id, state_dir, server, key, interval):
    with sqlite3.connect(state_dir / "state.sqlite3") as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
        row = db.execute(
            "SELECT equipment, path, sequence, sha256"
            + (", kind" if "kind" in columns else ", 'content'")
            + (", event_kind" if "event_kind" in columns else ", 'auto'")
            + " FROM jobs WHERE id=?",
            (job_id,),
        ).fetchone()
    if not row:
        raise ValueError("로컬 작업 기록에서 해당 작업을 찾을 수 없습니다.")
    equipment, relative, sequence, sha256, kind, event_kind = row
    headers = {
        "X-Agent-Key": key,
        "X-Job-Id": job_id,
        "X-Equipment-Id": equipment,
        "X-Relative-Path": quote(relative, safe="/"),
        "X-Sequence": str(sequence),
        "X-SHA256": sha256,
        "X-Event-Kind": event_kind,
    }
    while True:
        if kind == "content" and not (state_dir / job_id).is_file():
            # 서버에 사본이나 완료 결과가 남았는지 먼저 확인한다.
            break
        try:
            if kind != "content":
                response = requests.post(
                    f"{server}/api/file-events/",
                    headers={"X-Agent-Key": key, "X-Equipment-Id": equipment},
                    json={
                        "id": job_id,
                        "equipment": equipment,
                        "path": relative,
                        "sequence": sequence,
                        "kind": kind,
                    },
                    timeout=30,
                )
            else:
                with (
                    snapshot_lock(state_dir, job_id),
                    (state_dir / job_id).open("rb") as payload,
                ):
                    response = requests.post(
                        f"{server}/api/jobs/",
                        headers=headers,
                        files={"file": ("snapshot", payload)},
                        timeout=30,
                    )
            response.raise_for_status()
            break
        except requests.RequestException as exc:
            if (
                isinstance(exc, requests.HTTPError)
                and exc.response is not None
                and exc.response.status_code < 500
                and exc.response.status_code not in (408, 429)
            ):
                raise
            # POST 응답 유실은 수신 실패가 아니다. 같은 작업의 상태를 먼저 확인한다.
            try:
                status_response = requests.get(
                    f"{server}/api/jobs/{job_id}/",
                    headers={"X-Agent-Key": key, "X-Equipment-Id": equipment},
                    timeout=10,
                )
                if status_response.status_code != 404:
                    status_response.raise_for_status()
                    break
            except requests.RequestException as status_exc:
                if (
                    isinstance(status_exc, requests.HTTPError)
                    and status_exc.response is not None
                    and status_exc.response.status_code < 500
                    and status_exc.response.status_code not in (408, 429)
                ):
                    raise
            print("전송 결과를 확인하지 못해 다시 시도합니다.", flush=True)
            time.sleep(interval)
    while True:
        try:
            response = requests.get(
                f"{server}/api/jobs/{job_id}/", headers={"X-Agent-Key": key, "X-Equipment-Id": equipment}, timeout=10
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            # 서버나 DB가 잠시 중단돼도 완료 여부를 알 수 없으므로 사본을 유지한다.
            if (
                isinstance(exc, requests.HTTPError)
                and exc.response is not None
                and exc.response.status_code < 500
            ):
                raise
            print("서버 상태를 확인하지 못해 다시 시도합니다.", flush=True)
            time.sleep(interval)
            continue
        result = response.json()
        print(json.dumps(result, ensure_ascii=False), flush=True)
        missing_sequence = result.get("missing_sequence")
        if missing_sequence is not None:
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                previous = db.execute(
                    "SELECT id"
                    + (", kind" if "kind" in columns else ", 'content'")
                    + " FROM jobs WHERE equipment=? AND path=? AND sequence=?",
                    (equipment, relative, missing_sequence),
                ).fetchone()
            if previous and (
                previous[1] != "content" or (state_dir / previous[0]).is_file()
            ):
                try:
                    send(previous[0], state_dir, server, key, interval)
                except requests.HTTPError as exc:
                    if exc.response is not None and exc.response.status_code in (401, 403):
                        raise
                    print("이전 작업 전송에 실패해 다시 확인합니다.", flush=True)
                except (requests.RequestException, ValueError, FileNotFoundError):
                    print("이전 작업 전송에 실패해 다시 확인합니다.", flush=True)
            else:
                try:
                    response = requests.post(
                        f"{server}/api/jobs/{job_id}/skip-missing/",
                        headers={"X-Agent-Key": key, "X-Equipment-Id": equipment},
                        data={"sequence": missing_sequence},
                        timeout=10,
                    )
                    response.raise_for_status()
                except requests.RequestException as exc:
                    if isinstance(exc, requests.HTTPError) and exc.response is not None and exc.response.status_code in (401, 403):
                        raise
                    print("이전 작업 상태를 확인하지 못해 다시 시도합니다.", flush=True)
        if result["state"] == "complete":
            (state_dir / job_id).unlink(missing_ok=True)
            with sqlite3.connect(state_dir / "state.sqlite3") as db:
                db.execute("DELETE FROM jobs WHERE id=?", (job_id,))
            return
        if result["state"] == "skipped":
            print(
                "서버가 이 작업을 건너뛰었습니다. 로컬 사본은 보관됩니다.", flush=True
            )
            return
        if result["state"] == "failed":
            if result.get("server_recovery"):
                time.sleep(interval)
                continue
            if result.get("retransmit") and (state_dir / job_id).is_file():
                try:
                    with (
                        snapshot_lock(state_dir, job_id),
                        (state_dir / job_id).open("rb") as payload,
                    ):
                        response = requests.post(
                            f"{server}/api/jobs/",
                            headers=headers,
                            files={"file": ("snapshot", payload)},
                            timeout=30,
                        )
                    response.raise_for_status()
                except requests.RequestException as exc:
                    if isinstance(exc, requests.HTTPError) and exc.response is not None and exc.response.status_code in (401, 403):
                        raise
                    print("재전송에 실패해 다시 시도합니다.", flush=True)
                time.sleep(interval)
                continue
            raise RuntimeError("서버 처리에 실패했습니다. 로컬 사본은 보관됩니다.")
        time.sleep(interval)


def pending_jobs(state_dir, equipment):
    """재시작 전 남은 작업 중 현재 장비의 작업을 확보 순서로 찾는다."""
    recover_spool(state_dir)
    database = state_dir / "state.sqlite3"
    if not database.is_file():
        return []
    with sqlite3.connect(database) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'"
        ).fetchone():
            return []
        return [
            row[0]
            for row in db.execute(
                "SELECT id FROM jobs WHERE equipment=? ORDER BY rowid", (equipment,)
            )
        ]


def main():
    parser = argparse.ArgumentParser(description="장비 파일 하나를 서버에 전송합니다.")
    parser.add_argument("--root", type=Path, required=True, help="장비 디렉토리 경로")
    parser.add_argument("--equipment", required=True, help="장비 식별자")
    parser.add_argument("--file", help="장비 디렉토리를 기준으로 한 파일 상대 경로")
    parser.add_argument("--resume", help="다시 전송할 기존 로컬 작업 ID")
    parser.add_argument(
        "--resume-pending", action="store_true", help="남은 작업을 복구합니다"
    )
    parser.add_argument(
        "--watch", action="store_true", help="장비 폴더를 감시하고 초기 수집합니다"
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=Path(".agent-state"),
        help="로컬 작업 기록과 사본을 보관할 디렉토리",
    )
    parser.add_argument(
        "--server", default="http://127.0.0.1:8000", help="데이터 서버 주소"
    )
    parser.add_argument(
        "--interval", type=float, default=1, help="서버 작업 상태 확인 간격(초)"
    )
    args = parser.parse_args()
    if sum((bool(args.file), bool(args.resume), args.resume_pending, args.watch)) != 1:
        parser.error(
            "--file, --resume, --resume-pending 또는 --watch 중 하나만 지정해야 합니다."
        )
    key = os.environ.get("AGENT_API_KEY", "local-agent-key")
    if args.watch:
        from watcher import watch_directory

        watch_directory(
            args.root,
            args.equipment,
            args.state_dir,
            args.server.rstrip("/"),
            key,
            args.interval,
            prepare_collection_job,
            send_once,
            pending_jobs,
        )
        return
    from recovery import recover_local_state

    recover_local_state(
        args.state_dir, args.equipment, args.server.rstrip("/"), key, args.interval
    )
    old_jobs = pending_jobs(args.state_dir, args.equipment)
    if args.resume:
        old_jobs = [job_id for job_id in old_jobs if job_id != args.resume]
    server = args.server.rstrip("/")
    available_jobs = []
    for job_id in old_jobs:
        with sqlite3.connect(args.state_dir / "state.sqlite3") as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
            kind = db.execute(
                "SELECT "
                + ("kind" if "kind" in columns else "'content'")
                + " FROM jobs WHERE id=?",
                (job_id,),
            ).fetchone()
        if (kind and kind[0] != "content") or (args.state_dir / job_id).is_file():
            available_jobs.append(job_id)
        else:
            print(f"남은 사본이 없습니다: {job_id}", flush=True)
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [
            executor.submit(send, job_id, args.state_dir, server, key, args.interval)
            for job_id in available_jobs
        ]
        if not args.resume_pending:
            job_id = args.resume or prepare_collection_job(
                args.root.resolve(), args.file, args.equipment, args.state_dir
            )
            print(f"job_id={job_id}", flush=True)
            send(job_id, args.state_dir, server, key, args.interval)
        for future in futures:
            try:
                future.result()
            except (
                requests.RequestException,
                ValueError,
                OSError,
                RuntimeError,
            ) as exc:
                print(f"이전 작업 복구 실패: {exc}", flush=True)


if __name__ == "__main__":
    main()
