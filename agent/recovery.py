"""Agent 로컬 기록이 없을 때 서버의 순서를 복원한다."""

import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path

import requests


def recover_local_state(state_dir, equipment, server, key, interval):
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
                if (
                    not marker.exists()
                    and db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sequences'"
                    ).fetchone()
                    and db.execute(
                        "SELECT 1 FROM sequences WHERE equipment=? LIMIT 1",
                        (equipment,),
                    ).fetchone()
                ):
                    return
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
    headers = {"X-Agent-Key": key}
    incident_id = str(uuid.uuid4())
    if marker.exists():
        incident_id = json.loads(marker.read_text(encoding="utf-8"))["id"]
    while True:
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
            if damaged or files or marker.exists():
                if not marker.exists():
                    marker.write_text(json.dumps({"id": incident_id}), encoding="utf-8")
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
            with sqlite3.connect(database) as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS sequences (equipment TEXT, path TEXT, value INTEGER, PRIMARY KEY(equipment, path))"
                )
                for path, sequence in files.items():
                    db.execute(
                        "INSERT INTO sequences VALUES (?, ?, ?) ON CONFLICT(equipment, path) DO UPDATE SET value=MAX(value, excluded.value)",
                        (equipment, path, sequence),
                    )
            marker.unlink(missing_ok=True)
            return
        except requests.RequestException as exc:
            if (
                isinstance(exc, requests.HTTPError)
                and exc.response is not None
                and exc.response.status_code < 500
                and exc.response.status_code not in (408, 429)
            ):
                raise
            print("서버의 파일 순서를 확인하지 못해 다시 시도합니다.", flush=True)
            time.sleep(max(interval, 0.1))
