"""Agent 로컬 기록이 없을 때 서버의 순서를 복원한다."""

import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path

import requests


def begin_local_recovery(state_dir, equipment):
    state_dir.mkdir(parents=True, exist_ok=True)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", equipment):
        raise ValueError("장비 식별자가 올바르지 않습니다.")
    database = state_dir / "state.sqlite3"
    marker = state_dir / f".recovery-{equipment}.json"
    damaged = False
    if database.exists():
        try:
            with sqlite3.connect(database) as db:
                result = db.execute("PRAGMA quick_check").fetchone()
                if not result or result[0] != "ok":
                    raise sqlite3.DatabaseError("SQLite 상태 파일 검증 실패")
                has_recovery = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='recovery_state'"
                ).fetchone()
                pending = (
                    has_recovery
                    and db.execute(
                        "SELECT 1 FROM recovery_state WHERE equipment=? AND ready=0",
                        (equipment,),
                    ).fetchone()
                )
                if (
                    not marker.exists()
                    and not pending
                    and db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sequences'"
                    ).fetchone()
                    and db.execute(
                        "SELECT 1 FROM sequences WHERE equipment=? LIMIT 1",
                        (equipment,),
                    ).fetchone()
                ):
                    return False
        except sqlite3.OperationalError:
            # 잠금·권한 문제로 잠시 읽지 못한 DB를 손상으로 오인하지 않는다.
            raise
        except sqlite3.DatabaseError:
            damaged = True
            suffix = f".damaged-{uuid.uuid4()}"
            for source in (
                database,
                Path(str(database) + "-wal"),
                Path(str(database) + "-shm"),
            ):
                if source.exists():
                    os.replace(source, source.with_name(source.name + suffix))
    if not marker.exists():
        temporary = marker.with_name(marker.name + f".{uuid.uuid4()}.tmp")
        temporary.write_text(
            json.dumps({"id": str(uuid.uuid4()), "damaged": damaged}), encoding="utf-8"
        )
        os.replace(temporary, marker)
    with sqlite3.connect(database) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS recovery_state (equipment TEXT PRIMARY KEY, ready INTEGER NOT NULL)"
        )
        db.execute(
            "INSERT INTO recovery_state VALUES (?, 0) ON CONFLICT(equipment) DO UPDATE SET ready=0",
            (equipment,),
        )
    return True


def recover_local_state(
    state_dir, equipment, server, key, interval, *, stop_event=None
):
    state_dir.mkdir(parents=True, exist_ok=True)
    database = state_dir / "state.sqlite3"
    marker = state_dir / f".recovery-{equipment}.json"
    if not marker.exists() and not begin_local_recovery(state_dir, equipment):
        return True
    marker_data = json.loads(marker.read_text(encoding="utf-8"))
    incident_id = marker_data["id"]
    headers = {"X-Agent-Key": key, "X-Equipment-Id": equipment}
    while not (stop_event and stop_event.is_set()):
        try:
            response = requests.get(
                f"{server}/api/equipment/{equipment}/recovery/",
                headers=headers,
                timeout=10,
            )
            response.raise_for_status()
            data = response.json()
            files = data["files"]
            if (
                data["equipment"] != equipment
                or not isinstance(files, dict)
                or any(
                    not isinstance(path, str) or not isinstance(value, int) or value < 0
                    for path, value in files.items()
                )
            ):
                raise ValueError("서버 복구 정보가 올바르지 않습니다.")
            if stop_event and stop_event.is_set():
                return False
            if marker_data.get("damaged") or files:
                response = requests.post(
                    f"{server}/api/incidents/",
                    headers=headers,
                    json={
                        "id": incident_id,
                        "equipment": equipment,
                        "path": ".",
                        "kind": "local_state_lost",
                        "detail": "Agent 로컬 상태 기록이 없거나 손상돼 서버 순서를 기준으로 재수집합니다.",
                        "job_id": None,
                    },
                    timeout=10,
                )
                response.raise_for_status()
            if stop_event and stop_event.is_set():
                return False
            with sqlite3.connect(database) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    "CREATE TABLE IF NOT EXISTS sequences (equipment TEXT, path TEXT, value INTEGER, PRIMARY KEY(equipment, path))"
                )
                for path, sequence in files.items():
                    db.execute(
                        "INSERT INTO sequences VALUES (?, ?, ?) ON CONFLICT(equipment, path) DO UPDATE SET value=MAX(value, excluded.value)",
                        (equipment, path, sequence),
                    )
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'"
                ).fetchone():
                    provisional = db.execute(
                        "SELECT id, path FROM jobs WHERE equipment=? AND sequence IS NULL ORDER BY rowid",
                        (equipment,),
                    ).fetchall()
                    for job_id, path in provisional:
                        previous = db.execute(
                            "SELECT value FROM sequences WHERE equipment=? AND path=?",
                            (equipment, path),
                        ).fetchone()
                        sequence = (previous[0] if previous else 0) + 1
                        db.execute(
                            "INSERT INTO sequences VALUES (?, ?, ?) ON CONFLICT(equipment, path) DO UPDATE SET value=excluded.value",
                            (equipment, path, sequence),
                        )
                        db.execute(
                            "UPDATE jobs SET sequence=? WHERE id=?", (sequence, job_id)
                        )
                db.execute(
                    "CREATE TABLE IF NOT EXISTS recovery_state (equipment TEXT PRIMARY KEY, ready INTEGER NOT NULL)"
                )
                db.execute(
                    "INSERT INTO recovery_state VALUES (?, 1) ON CONFLICT(equipment) DO UPDATE SET ready=1",
                    (equipment,),
                )
            marker.unlink(missing_ok=True)
            return True
        except requests.RequestException as exc:
            if (
                isinstance(exc, requests.HTTPError)
                and exc.response is not None
                and exc.response.status_code < 500
                and exc.response.status_code not in (408, 429)
            ):
                raise
            print("서버의 파일 순서를 확인하지 못해 다시 시도합니다.", flush=True)
            if stop_event:
                stop_event.wait(max(interval, 0.1))
            else:
                time.sleep(max(interval, 0.1))
    return False
