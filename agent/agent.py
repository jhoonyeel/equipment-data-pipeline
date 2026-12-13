"""파일 하나를 전송하고 서버의 저장 완료 확인까지 로컬 사본을 보관한다."""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import time
import uuid
from pathlib import Path
from urllib.parse import quote

import requests


def copy_snapshot(source: Path, destination: Path) -> None:
    """원본을 읽어 사본을 만들고 읽는 동안 변경이 의심되면 사본을 버린다."""
    before = source.stat()
    created = False
    try:
        with source.open("rb") as reader, destination.open("xb") as writer:
            created = True
            shutil.copyfileobj(reader, writer, length=1024 * 1024)
        after = source.stat()
        if (before.st_size, before.st_mtime_ns, before.st_ino) != (
            after.st_size,
            after.st_mtime_ns,
            after.st_ino,
        ):
            raise RuntimeError(
                "파일을 읽는 동안 내용이 변경됐습니다. 나중에 다시 시도하세요."
            )
    except Exception:
        if created:
            destination.unlink(missing_ok=True)
        raise


def prepare_collection_job(root, relative, equipment, state_dir):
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
        job_id = str(uuid.uuid4())
        copy = state_dir / job_id
        copied = False
        try:
            copy_snapshot(source, copy)
            copied = True
            digest = hashlib.sha256()
            with copy.open("rb") as reader:
                for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                    digest.update(chunk)
            # 같은 파일의 동시 수집이 같은 순서 번호를 할당하지 않도록 한다.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT value FROM sequences WHERE equipment=? AND path=?",
                (equipment, relative),
            ).fetchone()
            sequence = (row[0] if row else 0) + 1
            db.execute(
                "INSERT INTO sequences VALUES (?, ?, ?) ON CONFLICT(equipment, path) DO UPDATE SET value=excluded.value",
                (equipment, relative, sequence),
            )
            db.execute(
                "INSERT INTO jobs VALUES (?, ?, ?, ?, ?)",
                (job_id, equipment, relative, sequence, digest.hexdigest()),
            )
        except Exception:
            if copied:
                copy.unlink(missing_ok=True)
            raise
    return job_id


def send(job_id, state_dir, server, key, interval):
    with sqlite3.connect(state_dir / "state.sqlite3") as db:
        row = db.execute(
            "SELECT equipment, path, sequence, sha256 FROM jobs WHERE id=?", (job_id,)
        ).fetchone()
    if not row:
        raise ValueError("로컬 작업 기록에서 해당 작업을 찾을 수 없습니다.")
    equipment, relative, sequence, sha256 = row
    headers = {
        "X-Agent-Key": key,
        "X-Job-Id": job_id,
        "X-Equipment-Id": equipment,
        "X-Relative-Path": quote(relative, safe="/"),
        "X-Sequence": str(sequence),
        "X-SHA256": sha256,
    }
    with (state_dir / job_id).open("rb") as payload:
        response = requests.post(
            f"{server}/api/jobs/",
            headers=headers,
            files={"file": ("snapshot", payload)},
            timeout=30,
        )
    response.raise_for_status()
    while True:
        try:
            response = requests.get(
                f"{server}/api/jobs/{job_id}/", headers={"X-Agent-Key": key}, timeout=10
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
                    "SELECT id FROM jobs WHERE equipment=? AND path=? AND sequence=?",
                    (equipment, relative, missing_sequence),
                ).fetchone()
            if previous and (state_dir / previous[0]).is_file():
                try:
                    send(previous[0], state_dir, server, key, interval)
                except requests.RequestException:
                    print("이전 작업 전송에 실패해 다시 확인합니다.", flush=True)
            else:
                try:
                    response = requests.post(
                        f"{server}/api/jobs/{job_id}/skip-missing/",
                        headers={"X-Agent-Key": key},
                        data={"sequence": missing_sequence},
                        timeout=10,
                    )
                    response.raise_for_status()
                except requests.RequestException:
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
            if result.get("retransmit") and (state_dir / job_id).is_file():
                try:
                    with (state_dir / job_id).open("rb") as payload:
                        response = requests.post(
                            f"{server}/api/jobs/",
                            headers=headers,
                            files={"file": ("snapshot", payload)},
                            timeout=30,
                        )
                    response.raise_for_status()
                except requests.RequestException:
                    print("재전송에 실패해 다시 시도합니다.", flush=True)
                time.sleep(interval)
                continue
            raise RuntimeError("서버 처리에 실패했습니다. 로컬 사본은 보관됩니다.")
        time.sleep(interval)


def main():
    parser = argparse.ArgumentParser(description="장비 파일 하나를 서버에 전송합니다.")
    parser.add_argument("--root", type=Path, required=True, help="장비 디렉토리 경로")
    parser.add_argument("--equipment", required=True, help="장비 식별자")
    parser.add_argument("--file", help="장비 디렉토리를 기준으로 한 파일 상대 경로")
    parser.add_argument("--resume", help="다시 전송할 기존 로컬 작업 ID")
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
    if bool(args.file) == bool(args.resume):
        parser.error("--file 또는 --resume 중 하나만 지정해야 합니다.")
    key = os.environ.get("AGENT_API_KEY", "local-agent-key")
    job_id = args.resume or prepare_collection_job(
        args.root.resolve(), args.file, args.equipment, args.state_dir
    )
    print(f"job_id={job_id}", flush=True)
    send(job_id, args.state_dir, args.server.rstrip("/"), key, args.interval)


if __name__ == "__main__":
    main()
