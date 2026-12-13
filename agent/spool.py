"""Agent 사본 디스크 한도와 사본 제거 기록을 관리한다."""

import fcntl
import shutil
import sqlite3
from contextlib import ExitStack, contextmanager
from pathlib import Path


class SpoolCapacityError(RuntimeError):
    """안전하게 사본을 보관할 공간을 확보하지 못했다."""


@contextmanager
def _lock(path, *, blocking=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def snapshot_lock(state_dir, job_id, *, blocking=True):
    return _lock(state_dir / ".spool" / "locks" / job_id, blocking=blocking)


def _ensure_schema(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS snapshot_reservations (id TEXT PRIMARY KEY, size INTEGER NOT NULL)"
    )
    db.execute("""CREATE TABLE IF NOT EXISTS snapshot_losses (
        id TEXT PRIMARY KEY, equipment TEXT NOT NULL, path TEXT NOT NULL,
        sequence INTEGER NOT NULL, reason TEXT NOT NULL, recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    db.commit()


def _reconcile_quarantine(state_dir, db):
    quarantine = state_dir / ".spool" / "evicted"
    if not quarantine.exists():
        return
    for path in quarantine.iterdir():
        if not path.is_file() or path.is_symlink():
            continue
        original = state_dir / path.name
        if db.execute("SELECT 1 FROM jobs WHERE id=?", (path.name,)).fetchone():
            if not original.exists():
                path.replace(original)
        else:
            path.unlink(missing_ok=True)


def _cleanup_reservations(state_dir, db):
    for job_id, _size in db.execute(
        "SELECT id, size FROM snapshot_reservations"
    ).fetchall():
        with snapshot_lock(state_dir, job_id, blocking=False) as acquired:
            if not acquired:
                continue
            if not db.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone():
                (state_dir / job_id).unlink(missing_ok=True)
            db.execute("DELETE FROM snapshot_reservations WHERE id=?", (job_id,))
    db.commit()


def _quota_bytes(state_dir, percent, reserve_percent):
    if not (0 < percent <= 100 and 0 <= reserve_percent < 100):
        raise ValueError("사본 한도와 여유 공간 비율이 올바르지 않습니다.")
    total, _used, free = shutil.disk_usage(state_dir)
    return total * percent // 100, free - total * reserve_percent // 100


def recover_spool(state_dir: Path):
    """종료 중 남은 격리 사본과 예약을 로컬 작업 기록과 대조한다."""
    database = state_dir / "state.sqlite3"
    if not database.is_file():
        return
    with _lock(state_dir / ".spool" / "quota.lock"), sqlite3.connect(database) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'"
        ).fetchone():
            return
        _ensure_schema(db)
        _reconcile_quarantine(state_dir, db)
        _cleanup_reservations(state_dir, db)


@contextmanager
def reserve_snapshot(
    state_dir: Path, job_id: str, size: int, *, percent=10, reserve_percent=10
):
    """복사 공간을 예약한다. 진행 중 사본은 제외하고 오래된 미확인 사본부터 제거한다."""
    state_dir.mkdir(parents=True, exist_ok=True)
    metadata = state_dir / ".spool"
    with snapshot_lock(state_dir, job_id):
        with (
            _lock(metadata / "quota.lock"),
            sqlite3.connect(state_dir / "state.sqlite3") as db,
        ):
            _ensure_schema(db)
            _reconcile_quarantine(state_dir, db)
            _cleanup_reservations(state_dir, db)
            quota, free = _quota_bytes(state_dir, percent, reserve_percent)
            if size > quota:
                raise SpoolCapacityError(
                    "단일 파일이 사본 한도보다 큽니다. 대용량 처리 정책은 이슈 #14에서 다룹니다."
                )
            reserved = db.execute(
                "SELECT COALESCE(SUM(size), 0) FROM snapshot_reservations"
            ).fetchone()[0]
            rows = db.execute(
                "SELECT id, equipment, path, sequence FROM jobs ORDER BY rowid"
            ).fetchall()
            files = [
                (row, state_dir / row[0])
                for row in rows
                if Path(row[0]).name == row[0] and (state_dir / row[0]).is_file()
            ]
            used = sum(path.stat().st_size for _, path in files)
            required = max(0, used + reserved + size - quota, reserved + size - free)
            with ExitStack() as held:
                candidates = []
                reclaim = 0
                for row, path in files:
                    if reclaim >= required:
                        break
                    acquired = held.enter_context(
                        snapshot_lock(state_dir, row[0], blocking=False)
                    )
                    if acquired:
                        candidates.append((row, path))
                        reclaim += path.stat().st_size
                if reclaim < required:
                    raise SpoolCapacityError(
                        "진행 중인 사본을 보호하면서 필요한 공간을 확보하지 못했습니다."
                    )
                moved = []
                try:
                    db.execute("BEGIN IMMEDIATE")
                    quarantine = metadata / "evicted"
                    if candidates:
                        quarantine.mkdir(parents=True, exist_ok=True)
                    for (old_id, equipment, relative, sequence), path in candidates:
                        destination = quarantine / old_id
                        path.replace(destination)
                        moved.append((path, destination))
                        db.execute(
                            "INSERT OR IGNORE INTO snapshot_losses (id, equipment, path, sequence, reason) VALUES (?, ?, ?, ?, ?)",
                            (
                                old_id,
                                equipment,
                                relative,
                                sequence if sequence is not None else 0,
                                "저장 완료 미확인 사본이 공간 한도로 제거됨",
                            ),
                        )
                        db.execute("DELETE FROM jobs WHERE id=?", (old_id,))
                    db.execute(
                        "INSERT INTO snapshot_reservations VALUES (?, ?)",
                        (job_id, size),
                    )
                    db.commit()
                except Exception:
                    db.rollback()
                    for path, destination in moved:
                        if destination.exists():
                            destination.replace(path)
                    raise
                for _path, destination in moved:
                    destination.unlink(missing_ok=True)
                    print(f"저장 완료 미확인 사본 제거: {destination.name}", flush=True)
        try:
            yield
        finally:
            with (
                _lock(metadata / "quota.lock"),
                sqlite3.connect(state_dir / "state.sqlite3") as db,
            ):
                db.execute("DELETE FROM snapshot_reservations WHERE id=?", (job_id,))
                if not db.execute(
                    "SELECT 1 FROM jobs WHERE id=?", (job_id,)
                ).fetchone():
                    (state_dir / job_id).unlink(missing_ok=True)
