"""로컬 실패 기록을 서버가 확인할 때까지 중복 없이 전달한다."""

import sqlite3
import uuid

import requests


def report_pending_incidents(state_dir, equipment, server, key):
    database = state_dir / "state.sqlite3"
    if not database.exists():
        return
    with sqlite3.connect(database) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS incident_outbox (source TEXT, source_id INTEGER, id TEXT NOT NULL, reported INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(source, source_id))"
        )
        tables = {
            row[0]
            for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        for table in ("capture_failures", "snapshot_losses"):
            if table not in tables:
                continue
            for (rowid,) in db.execute(
                f"SELECT rowid FROM {table} WHERE equipment=?", (equipment,)
            ).fetchall():
                db.execute(
                    "INSERT OR IGNORE INTO incident_outbox (source, source_id, id) VALUES (?, ?, ?)",
                    (table, rowid, str(uuid.uuid4())),
                )
        db.commit()
        pending = db.execute(
            "SELECT source, source_id, id FROM incident_outbox WHERE reported=0"
        ).fetchall()
        for table, rowid, incident_id in pending:
            if table == "capture_failures":
                row = db.execute(
                    "SELECT equipment, path, error FROM capture_failures WHERE rowid=? AND equipment=?",
                    (rowid, equipment),
                ).fetchone()
                if not row:
                    continue
                equip, path, detail = row
                job_id, kind = None, "capture_failure"
            elif table == "snapshot_losses":
                row = db.execute(
                    "SELECT equipment, path, reason, id FROM snapshot_losses WHERE rowid=? AND equipment=?",
                    (rowid, equipment),
                ).fetchone()
                if not row:
                    continue
                equip, path, detail, job_id = row
                kind = "snapshot_removed"
            else:
                continue
            response = requests.post(
                f"{server}/api/incidents/",
                headers={"X-Agent-Key": key, "X-Equipment-Id": equipment},
                json={
                    "id": incident_id,
                    "equipment": equip,
                    "path": path,
                    "detail": detail[:4000],
                    "kind": kind,
                    "job_id": job_id,
                },
                timeout=10,
            )
            response.raise_for_status()
            db.execute(
                "UPDATE incident_outbox SET reported=1 WHERE source=? AND source_id=?",
                (table, rowid),
            )
            db.commit()
