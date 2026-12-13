import hashlib
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, current_thread
from unittest.mock import patch

from celery.exceptions import Retry
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, close_old_connections, transaction
from django.db import OperationalError as DatabaseError
from django.test import (
    TestCase,
    TransactionTestCase,
    override_settings,
    skipUnlessDBFeature,
)
from django.utils import timezone
from kombu.exceptions import OperationalError

from .models import EquipmentFile, FileEvent, FileVersion, Job, SkippedSequence
from .tasks import (
    cleanup_abandoned_attempt_files,
    cleanup_completed_incoming_files,
    recover_pending_jobs,
    store_job,
)


class ProcessingConstraintTests(TestCase):
    def test_processing_requires_attempt_and_progress(self):
        """처리 중인 작업은 시도 ID와 진행 시각이 모두 필요하다."""
        job = Job.objects.create(
            equipment_id="eqA",
            relative_path="constraint.csv",
            sequence=1,
            sha256=hashlib.sha256(b"data").hexdigest(),
            state=Job.State.READY,
        )
        for attempt_id, progress_at in (
            (None, None),
            (uuid.uuid4(), None),
            (None, timezone.now()),
        ):
            with (
                self.subTest(attempt_id=attempt_id, progress_at=progress_at),
                self.assertRaises(IntegrityError),
                transaction.atomic(),
            ):
                Job.objects.filter(pk=job.pk).update(
                    state=Job.State.PROCESSING,
                    attempt_id=attempt_id,
                    progress_at=progress_at,
                )
        Job.objects.filter(pk=job.pk).update(
            state=Job.State.PROCESSING,
            attempt_id=uuid.uuid4(),
            progress_at=timezone.now(),
        )
        job.refresh_from_db()
        self.assertEqual(job.state, Job.State.PROCESSING)


class StoreJobCleanupTests(TestCase):
    def test_cleanup_failure_does_not_reverse_completed_job(self):
        """저장 완료 후 임시 파일 삭제 실패는 수집 결과를 바꾸지 않는다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            content = b"equipment data"
            job = Job.objects.create(
                equipment_id="eqA",
                relative_path="result.csv",
                sequence=1,
                sha256=hashlib.sha256(content).hexdigest(),
                state=Job.State.READY,
            )
            incoming = Path(directory) / "incoming" / str(job.id)
            incoming.parent.mkdir()
            incoming.write_bytes(content)

            original_unlink = Path.unlink

            def fail_incoming_cleanup(path, *args, **kwargs):
                if path == incoming:
                    raise PermissionError("임시 파일 삭제 실패")
                return original_unlink(path, *args, **kwargs)

            with (
                patch.object(
                    Path, "unlink", autospec=True, side_effect=fail_incoming_cleanup
                ),
                self.assertLogs("ingestion.tasks", level="WARNING") as logs,
            ):
                store_job.run(str(job.id))

            job.refresh_from_db()
            self.assertEqual(job.state, Job.State.COMPLETE)
            self.assertEqual(FileVersion.objects.filter(job=job).count(), 1)
            self.assertEqual(
                FileEvent.objects.filter(job=job, kind="created").count(), 1
            )
            self.assertEqual(Path(job.version.stored_path).read_bytes(), content)
            self.assertTrue(incoming.exists())
            self.assertIn(str(job.id), logs.output[0])


class PeriodicCleanupTests(TestCase):
    def test_only_old_completed_incoming_files_are_removed(self):
        """완료된 작업의 오래된 임시 파일만 지우고 재시도 대상은 보존한다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(
                DATA_ROOT=Path(directory), TEMP_CLEANUP_MIN_AGE_SECONDS=3600
            ),
        ):
            incoming = Path(directory) / "incoming"
            incoming.mkdir()
            versions = Path(directory) / "versions"
            versions.mkdir()
            jobs = {}
            for state in (
                Job.State.COMPLETE,
                Job.State.RECEIVING,
                Job.State.READY,
                Job.State.PROCESSING,
                Job.State.RETRYING,
                Job.State.FAILED,
            ):
                job = Job.objects.create(
                    equipment_id="eqA",
                    relative_path=f"{state}.csv",
                    sequence=1,
                    sha256=hashlib.sha256(b"data").hexdigest(),
                    state=state,
                    attempt_id=uuid.uuid4() if state == Job.State.PROCESSING else None,
                    progress_at=timezone.now()
                    if state == Job.State.PROCESSING
                    else None,
                )
                jobs[state] = job
                path = incoming / str(job.id)
                path.write_bytes(b"data")
                old = time.time() - 7200
                os.utime(path, (old, old))

            recent = Job.objects.create(
                equipment_id="eqA",
                relative_path="recent.csv",
                sequence=1,
                sha256=hashlib.sha256(b"data").hexdigest(),
                state=Job.State.COMPLETE,
            )
            (incoming / str(recent.id)).write_bytes(b"data")
            final = versions / str(jobs[Job.State.COMPLETE].id)
            final.write_bytes("보존해야 할 최종 내용".encode())
            unknown = incoming / "기록되지-않은-파일"
            unknown.write_bytes(b"unknown")
            orphan = incoming / str(uuid.uuid4())
            orphan.write_bytes(b"unknown job")
            old = time.time() - 7200
            os.utime(orphan, (old, old))

            cleanup_completed_incoming_files.run()
            cleanup_completed_incoming_files.run()

            self.assertFalse((incoming / str(jobs[Job.State.COMPLETE].id)).exists())
            for state in (
                Job.State.RECEIVING,
                Job.State.READY,
                Job.State.PROCESSING,
                Job.State.RETRYING,
                Job.State.FAILED,
            ):
                self.assertTrue((incoming / str(jobs[state].id)).exists())
            self.assertTrue((incoming / str(recent.id)).exists())
            self.assertTrue(unknown.exists())
            self.assertTrue(orphan.exists())
            self.assertEqual(final.read_bytes(), "보존해야 할 최종 내용".encode())

            completed = jobs[Job.State.COMPLETE]
            completed.refresh_from_db()
            self.assertEqual(completed.state, Job.State.COMPLETE)

            response = self.client.post(
                "/api/jobs/",
                HTTP_HOST="localhost",
                HTTP_X_AGENT_KEY=settings.AGENT_API_KEY,
                HTTP_X_JOB_ID=str(completed.id),
                HTTP_X_EQUIPMENT_ID=completed.equipment_id,
                HTTP_X_RELATIVE_PATH=completed.relative_path,
                HTTP_X_SEQUENCE=str(completed.sequence),
                HTTP_X_SHA256=completed.sha256,
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["state"], Job.State.COMPLETE)

    def test_cleanup_failure_does_not_block_other_files_and_can_retry(self):
        """한 파일의 정리 실패가 다른 파일을 막지 않고 다음 정리에서 재시도한다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(
                DATA_ROOT=Path(directory), TEMP_CLEANUP_MIN_AGE_SECONDS=0
            ),
        ):
            incoming = Path(directory) / "incoming"
            incoming.mkdir()
            jobs = [
                Job.objects.create(
                    equipment_id="eqA",
                    relative_path=f"{number}.csv",
                    sequence=1,
                    sha256=hashlib.sha256(b"data").hexdigest(),
                    state=Job.State.COMPLETE,
                )
                for number in range(2)
            ]
            paths = [incoming / str(job.id) for job in jobs]
            for path in paths:
                path.write_bytes(b"data")

            original_unlink = Path.unlink

            def fail_one(path, *args, **kwargs):
                if path == paths[0]:
                    raise PermissionError("임시 파일 삭제 실패")
                return original_unlink(path, *args, **kwargs)

            with (
                patch.object(Path, "unlink", autospec=True, side_effect=fail_one),
                self.assertLogs("ingestion.tasks", level="WARNING"),
            ):
                cleanup_completed_incoming_files.run()

            self.assertTrue(paths[0].exists())
            self.assertFalse(paths[1].exists())
            cleanup_completed_incoming_files.run()
            self.assertFalse(paths[0].exists())

    def test_storage_failure_retries_and_preserves_snapshot(self):
        """파일 저장이 일시 실패하면 같은 작업을 재시도하고 나중에 완료한다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            job = Job.objects.create(
                equipment_id="eqA",
                relative_path="result.csv",
                sequence=1,
                sha256=hashlib.sha256(b"data").hexdigest(),
                state=Job.State.READY,
            )
            incoming = Path(directory) / "incoming" / str(job.id)
            incoming.parent.mkdir()
            incoming.write_bytes(b"data")

            original_open = Path.open

            def fail_destination(path, *args, **kwargs):
                if args and args[0] == "xb":
                    raise OSError("저장 실패")
                return original_open(path, *args, **kwargs)

            with (
                patch.object(Path, "open", autospec=True, side_effect=fail_destination),
                patch.object(store_job, "retry", side_effect=Retry()) as retry,
                self.assertRaises(Retry),
            ):
                store_job.run(str(job.id))

            job.refresh_from_db()
            self.assertEqual(job.state, Job.State.RETRYING)
            self.assertFalse(FileVersion.objects.filter(job=job).exists())

            self.assertFalse(FileEvent.objects.filter(job=job).exists())
            self.assertTrue(incoming.exists())
            self.assertEqual(
                retry.call_args.kwargs["countdown"],
                settings.STORAGE_RETRY_DELAY_SECONDS,
            )

            store_job.run(str(job.id))
            job.refresh_from_db()
            self.assertEqual(job.state, Job.State.COMPLETE)
            self.assertEqual(job.error, "")
            self.assertEqual(Path(job.version.stored_path).read_bytes(), b"data")
            self.assertEqual(FileVersion.objects.filter(job=job).count(), 1)
            self.assertEqual(FileEvent.objects.filter(job=job).count(), 1)

    def test_missing_snapshot_does_not_retry_without_data(self):
        """서버 임시 파일이 없으면 반복 저장 대신 실패를 표시한다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            job = Job.objects.create(
                equipment_id="eqA",
                relative_path="missing.csv",
                sequence=1,
                sha256=hashlib.sha256(b"data").hexdigest(),
                state=Job.State.READY,
            )
            with self.assertRaises(FileNotFoundError):
                store_job.run(str(job.id))
            job.refresh_from_db()
            self.assertEqual(job.state, Job.State.FAILED)
            self.assertFalse(FileVersion.objects.filter(job=job).exists())


class AbandonedAttemptCleanupTests(TestCase):
    def test_cleanup_preserves_active_and_referenced_files(self):
        """만료된 미참조 시도만 지우고 활성·버전·최신 파일을 보존한다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(
                DATA_ROOT=Path(directory), ATTEMPT_CLEANUP_MIN_AGE_SECONDS=3600
            ),
        ):
            job = Job.objects.create(
                equipment_id="eqA",
                relative_path="data.csv",
                sequence=1,
                sha256=hashlib.sha256(b"data").hexdigest(),
                state=Job.State.PROCESSING,
                attempt_id=uuid.uuid4(),
                progress_at=timezone.now(),
            )
            attempts = Path(directory) / "versions" / "attempts" / str(job.id)
            attempts.mkdir(parents=True)
            active = attempts / str(job.attempt_id)
            retained = attempts / str(uuid.uuid4())
            abandoned = attempts / str(uuid.uuid4())
            recent = attempts / str(uuid.uuid4())
            for path in (active, retained, abandoned, recent):
                path.write_bytes(b"data")
            old = time.time() - 7200
            for path in (active, retained, abandoned):
                os.utime(path, (old, old))
            FileVersion.objects.create(
                job=job, stored_path=str(retained), sha256=job.sha256
            )
            unknown_job = attempts.parent / str(uuid.uuid4())
            unknown_job.mkdir()
            unknown_file = unknown_job / str(uuid.uuid4())
            unknown_file.write_bytes(b"data")
            os.utime(unknown_file, (old, old))

            cleanup_abandoned_attempt_files.run()
            cleanup_abandoned_attempt_files.run()

            self.assertFalse(abandoned.exists())
            for path in (active, retained, recent, unknown_file):
                self.assertTrue(path.exists())

    def test_cleanup_failure_does_not_block_other_attempts(self):
        """한 파일의 삭제 실패는 다른 파일의 정리를 막지 않는다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(
                DATA_ROOT=Path(directory), ATTEMPT_CLEANUP_MIN_AGE_SECONDS=0
            ),
        ):
            job = Job.objects.create(
                equipment_id="eqA",
                relative_path="data.csv",
                sequence=1,
                sha256=hashlib.sha256(b"data").hexdigest(),
                state=Job.State.RETRYING,
            )
            attempts = Path(directory) / "versions" / "attempts" / str(job.id)
            attempts.mkdir(parents=True)
            blocked, other = (attempts / str(uuid.uuid4()) for _ in range(2))
            blocked.write_bytes(b"data")
            other.write_bytes(b"data")
            original_unlink = Path.unlink

            def fail_one(path, *args, **kwargs):
                if path == blocked:
                    raise PermissionError("삭제 실패")
                return original_unlink(path, *args, **kwargs)

            with (
                patch.object(Path, "unlink", autospec=True, side_effect=fail_one),
                self.assertLogs("ingestion.tasks", level="WARNING"),
            ):
                cleanup_abandoned_attempt_files.run()
            self.assertTrue(blocked.exists())
            self.assertFalse(other.exists())
            cleanup_abandoned_attempt_files.run()
            self.assertFalse(blocked.exists())


class VersionDeduplicationTests(TestCase):
    def test_same_file_and_hash_reuse_version_but_record_each_job(self):
        """같은 파일과 내용은 버전을 공유하고 각 수집 이력은 남긴다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            incoming = Path(directory) / "incoming"
            incoming.mkdir()
            jobs = []
            for sequence, content in enumerate((b"A", b"B", b"A"), start=1):
                job = Job.objects.create(
                    equipment_id="eqA",
                    relative_path="result.csv",
                    sequence=sequence,
                    sha256=hashlib.sha256(content).hexdigest(),
                    state=Job.State.READY,
                )
                (incoming / str(job.id)).write_bytes(content)
                store_job.run(str(job.id))
                job.refresh_from_db()
                jobs.append(job)

            self.assertEqual(FileVersion.objects.count(), 2)
            self.assertEqual(FileEvent.objects.count(), 3)
            self.assertEqual(jobs[0].resolved_version_id, jobs[2].resolved_version_id)
            file_state = EquipmentFile.objects.get(
                equipment_id="eqA", relative_path="result.csv"
            )
            self.assertEqual(file_state.last_sequence, 3)
            self.assertEqual(file_state.active_version_id, jobs[2].resolved_version_id)
            self.assertNotEqual(
                jobs[0].resolved_version_id, jobs[1].resolved_version_id
            )
            self.assertEqual(
                Path(jobs[2].resolved_version.stored_path).read_bytes(), b"A"
            )
            self.assertFalse((incoming / str(jobs[2].id)).exists())
            self.assertEqual(
                len(
                    [
                        path
                        for path in (Path(directory) / "versions").rglob("*")
                        if path.is_file()
                    ]
                ),
                2,
            )
            response = self.client.get(
                f"/api/jobs/{jobs[2].id}/",
                HTTP_HOST="localhost",
                HTTP_X_AGENT_KEY=settings.AGENT_API_KEY,
            )
            self.assertEqual(response.json()["version_id"], jobs[0].resolved_version_id)

    def test_same_hash_in_other_equipment_or_path_is_not_reused(self):
        """다른 장비나 경로는 내용이 같아도 별도의 파일이다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            incoming = Path(directory) / "incoming"
            incoming.mkdir()
            for equipment, path in (
                ("eqA", "a.csv"),
                ("eqA", "b.csv"),
                ("eqB", "a.csv"),
            ):
                job = Job.objects.create(
                    equipment_id=equipment,
                    relative_path=path,
                    sequence=1,
                    sha256=hashlib.sha256(b"same").hexdigest(),
                    state=Job.State.READY,
                )
                (incoming / str(job.id)).write_bytes(b"same")
                store_job.run(str(job.id))
            self.assertEqual(FileVersion.objects.count(), 3)

    def test_missing_existing_file_does_not_get_reused(self):
        """기존 버전의 파일이 없다면 새 사본으로 복원 가능한 버전을 저장한다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            incoming = Path(directory) / "incoming"
            incoming.mkdir()
            jobs = []
            for sequence in (1, 2):
                job = Job.objects.create(
                    equipment_id="eqA",
                    relative_path="a.csv",
                    sequence=sequence,
                    sha256=hashlib.sha256(b"same").hexdigest(),
                    state=Job.State.READY,
                )
                (incoming / str(job.id)).write_bytes(b"same")
                store_job.run(str(job.id))
                job.refresh_from_db()
                jobs.append(job)
                if sequence == 1:
                    Path(job.resolved_version.stored_path).unlink()
            self.assertNotEqual(
                jobs[0].resolved_version_id, jobs[1].resolved_version_id
            )
            self.assertTrue(Path(jobs[1].resolved_version.stored_path).is_file())


class ConcurrentVersionDeduplicationTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_stale_attempt_cannot_publish_after_recovery(self):
        """권한을 잃은 Worker가 늦게 끝나도 새 버전을 덮어쓰지 않는다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            job = Job.objects.create(
                equipment_id="eqA",
                relative_path="stale.csv",
                sequence=1,
                sha256=hashlib.sha256(b"data").hexdigest(),
                state=Job.State.READY,
            )
            incoming = Path(directory) / "incoming" / str(job.id)
            incoming.parent.mkdir()
            incoming.write_bytes(b"data")
            started, release = Event(), Event()
            original_open = Path.open

            class SlowWriter:
                def __init__(self, wrapped):
                    self.wrapped = wrapped

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return self.wrapped.__exit__(*args)

                def write(self, data):
                    started.set()
                    if not release.wait(10):
                        raise TimeoutError("테스트 Worker 대기 시간 초과")
                    return self.wrapped.write(data)

            def open_file(path, *args, **kwargs):
                opened = original_open(path, *args, **kwargs)
                if (
                    args
                    and args[0] == "xb"
                    and current_thread().name.startswith("old-worker")
                ):
                    return SlowWriter(opened)
                return opened

            def run_old():
                close_old_connections()
                try:
                    store_job.run(str(job.id))
                finally:
                    close_old_connections()

            with (
                patch.object(Path, "open", autospec=True, side_effect=open_file),
                ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="old-worker"
                ) as executor,
            ):
                future = executor.submit(run_old)
                try:
                    self.assertTrue(started.wait(10))
                    job.refresh_from_db()
                    self.assertEqual(job.state, Job.State.PROCESSING)
                    old_attempt = job.attempt_id
                    with (
                        override_settings(JOB_STALE_SECONDS=-1),
                        patch.object(store_job, "delay"),
                    ):
                        recover_pending_jobs.run()
                    store_job.run(str(job.id))
                    job.refresh_from_db()
                    self.assertEqual(job.state, Job.State.COMPLETE)
                    self.assertNotEqual(job.attempt_id, old_attempt)
                finally:
                    release.set()
                future.result(timeout=10)
            self.assertEqual(FileVersion.objects.count(), 1)
            self.assertEqual(FileEvent.objects.count(), 1)
            self.assertEqual(
                Path(job.resolved_version.stored_path).read_bytes(), b"data"
            )

    @skipUnlessDBFeature("has_select_for_update")
    def test_two_workers_do_not_create_duplicate_versions(self):
        """두 Worker가 같은 파일을 동시에 처리해도 버전은 한 번만 생성한다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            incoming = Path(directory) / "incoming"
            incoming.mkdir()
            jobs = []
            for sequence in (1, 2):
                job = Job.objects.create(
                    equipment_id="eqA",
                    relative_path="same.csv",
                    sequence=sequence,
                    sha256=hashlib.sha256(b"same").hexdigest(),
                    state=Job.State.READY,
                )
                (incoming / str(job.id)).write_bytes(b"same")
                jobs.append(job)
            barrier = Barrier(2)

            def process(job_id):
                close_old_connections()
                try:
                    barrier.wait(timeout=10)
                    store_job.run(str(job_id))
                finally:
                    close_old_connections()

            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = [executor.submit(process, job.id) for job in jobs]
                for future in futures:
                    future.result(timeout=20)

            # 2번이 먼저 실행되어 대기했다면 복구 작업이 다시 실행한다.
            store_job.run(str(jobs[1].id))

            for job in jobs:
                job.refresh_from_db()
                self.assertEqual(job.state, Job.State.COMPLETE)
            self.assertEqual(FileVersion.objects.count(), 1)
            self.assertEqual(FileEvent.objects.count(), 2)
            self.assertEqual(jobs[0].resolved_version_id, jobs[1].resolved_version_id)


class OrderedRecoveryTests(TestCase):
    def test_failed_missing_file_accepts_same_job_again(self):
        """서버 수신 파일이 없으면 Agent가 같은 ID의 사본을 다시 보낸다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            job = Job.objects.create(
                equipment_id="eqA",
                relative_path="retry.csv",
                sequence=1,
                sha256=hashlib.sha256(b"B").hexdigest(),
                state=Job.State.FAILED,
            )
            headers = {
                "HTTP_HOST": "localhost",
                "HTTP_X_AGENT_KEY": settings.AGENT_API_KEY,
                "HTTP_X_JOB_ID": str(job.id),
                "HTTP_X_EQUIPMENT_ID": "eqA",
                "HTTP_X_RELATIVE_PATH": "retry.csv",
                "HTTP_X_SEQUENCE": "1",
                "HTTP_X_SHA256": job.sha256,
            }
            status = self.client.get(f"/api/jobs/{job.id}/", **headers)
            self.assertTrue(status.json()["retransmit"])
            with patch.object(store_job, "delay"):
                response = self.client.post(
                    "/api/jobs/",
                    {"file": SimpleUploadedFile("snapshot", b"B")},
                    **headers,
                )
            self.assertEqual(response.status_code, 202)
            job.refresh_from_db()
            self.assertEqual(job.state, Job.State.READY)
            self.assertEqual(
                (Path(directory) / "incoming" / str(job.id)).read_bytes(), b"B"
            )

    def test_missing_predecessor_is_recorded_before_successor_runs(self):
        """서버와 Agent에 없는 이전 순서는 기록한 뒤에만 다음 작업을 처리한다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            incoming = Path(directory) / "incoming"
            incoming.mkdir()
            successor = Job.objects.create(
                equipment_id="eqA",
                relative_path="missing.csv",
                sequence=2,
                sha256=hashlib.sha256(b"C").hexdigest(),
                state=Job.State.READY,
            )
            (incoming / str(successor.id)).write_bytes(b"C")
            EquipmentFile.objects.create(
                equipment_id="eqA", relative_path="missing.csv"
            )
            url = f"/api/jobs/{successor.id}/"
            headers = {
                "HTTP_HOST": "localhost",
                "HTTP_X_AGENT_KEY": settings.AGENT_API_KEY,
            }
            self.assertEqual(
                self.client.get(url, **headers).json()["missing_sequence"], 1
            )
            response = self.client.post(
                url + "skip-missing/", {"sequence": 1}, **headers
            )
            self.assertEqual(response.json()["state"], "skipped")
            self.assertTrue(SkippedSequence.objects.filter(sequence=1).exists())
            store_job.run(str(successor.id))
            successor.refresh_from_db()
            self.assertEqual(successor.state, Job.State.COMPLETE)
            self.assertEqual(
                EquipmentFile.objects.get(relative_path="missing.csv").last_sequence, 2
            )
            late = self.client.post(
                "/api/jobs/",
                {"file": SimpleUploadedFile("snapshot", b"B")},
                HTTP_HOST="localhost",
                HTTP_X_AGENT_KEY=settings.AGENT_API_KEY,
                HTTP_X_JOB_ID=str(uuid.uuid4()),
                HTTP_X_EQUIPMENT_ID="eqA",
                HTTP_X_RELATIVE_PATH="missing.csv",
                HTTP_X_SEQUENCE="1",
                HTTP_X_SHA256=hashlib.sha256(b"B").hexdigest(),
            )
            self.assertEqual(late.status_code, 409)

    def test_missing_report_does_not_skip_processing_predecessor(self):
        """서버가 이전 작업을 처리 중이면 Agent 사본이 없어도 기다린다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            EquipmentFile.objects.create(equipment_id="eqA", relative_path="busy.csv")
            previous = Job.objects.create(
                equipment_id="eqA",
                relative_path="busy.csv",
                sequence=1,
                sha256=hashlib.sha256(b"B").hexdigest(),
                state=Job.State.PROCESSING,
                attempt_id=uuid.uuid4(),
                progress_at=timezone.now(),
            )
            successor = Job.objects.create(
                equipment_id="eqA",
                relative_path="busy.csv",
                sequence=2,
                sha256=hashlib.sha256(b"C").hexdigest(),
                state=Job.State.READY,
            )
            response = self.client.post(
                f"/api/jobs/{successor.id}/skip-missing/",
                {"sequence": 1},
                HTTP_HOST="localhost",
                HTTP_X_AGENT_KEY=settings.AGENT_API_KEY,
            )
            self.assertEqual(response.json()["state"], "waiting")
            previous.refresh_from_db()
            self.assertEqual(previous.state, Job.State.PROCESSING)
            self.assertFalse(SkippedSequence.objects.exists())

    def test_failed_older_job_is_skipped_only_with_waiting_successor(self):
        """후속 파일이 대기할 때 제한을 넘긴 실패만 건너뛰고 이력을 남긴다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(
                DATA_ROOT=Path(directory), JOB_RETRY_LIMIT_WITH_SUCCESSOR=2
            ),
        ):
            incoming = Path(directory) / "incoming"
            incoming.mkdir()
            old = Job.objects.create(
                equipment_id="eqA",
                relative_path="skip.csv",
                sequence=1,
                sha256=hashlib.sha256(b"B").hexdigest(),
                state=Job.State.RETRYING,
                failure_count=2,
            )
            new = Job.objects.create(
                equipment_id="eqA",
                relative_path="skip.csv",
                sequence=2,
                sha256=hashlib.sha256(b"C").hexdigest(),
                state=Job.State.READY,
            )
            (incoming / str(old.id)).write_bytes(b"B")
            (incoming / str(new.id)).write_bytes(b"C")
            store_job.run(str(old.id))
            old.refresh_from_db()
            self.assertEqual(old.state, Job.State.SKIPPED)
            self.assertEqual(FileEvent.objects.get(job=old).kind, "skipped")
            store_job.run(str(new.id))
            new.refresh_from_db()
            self.assertEqual(new.state, Job.State.COMPLETE)
            self.assertEqual(
                EquipmentFile.objects.get(
                    equipment_id="eqA", relative_path="skip.csv"
                ).active_version_id,
                new.resolved_version_id,
            )
            store_job.run(str(old.id))
            self.assertEqual(FileVersion.objects.count(), 1)

    def test_database_failure_after_file_write_can_retry(self):
        """최종 파일 기록 뒤 DB가 실패해도 작업을 다시 처리할 수 있다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            job = Job.objects.create(
                equipment_id="eqA",
                relative_path="db.csv",
                sequence=1,
                sha256=hashlib.sha256(b"data").hexdigest(),
                state=Job.State.READY,
            )
            incoming = Path(directory) / "incoming" / str(job.id)
            incoming.parent.mkdir()
            incoming.write_bytes(b"data")
            with (
                patch(
                    "ingestion.tasks.FileEvent.objects.get_or_create",
                    side_effect=DatabaseError("DB 중단"),
                ),
                self.assertRaises(DatabaseError),
            ):
                store_job.run(str(job.id))
            job.refresh_from_db()
            self.assertEqual(job.state, Job.State.PROCESSING)
            self.assertEqual(FileVersion.objects.count(), 0)
            self.assertTrue(incoming.exists())
            with (
                override_settings(JOB_STALE_SECONDS=-1),
                patch.object(store_job, "delay"),
            ):
                recover_pending_jobs.run()
            store_job.run(str(job.id))
            job.refresh_from_db()
            self.assertEqual(job.state, Job.State.COMPLETE)
            self.assertEqual(FileVersion.objects.count(), 1)

    def test_broker_failure_keeps_received_job_ready(self):
        """큐 등록 실패 시에도 접수된 파일과 준비 상태를 복구에 사용할 수 있다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            job_id = uuid.uuid4()
            with (
                patch.object(
                    store_job, "delay", side_effect=OperationalError("연결 실패")
                ),
                self.assertLogs("ingestion.views", level="WARNING"),
            ):
                response = self.client.post(
                    "/api/jobs/",
                    {"file": SimpleUploadedFile("snapshot", b"data")},
                    HTTP_HOST="localhost",
                    HTTP_X_AGENT_KEY=settings.AGENT_API_KEY,
                    HTTP_X_JOB_ID=str(job_id),
                    HTTP_X_EQUIPMENT_ID="eqA",
                    HTTP_X_RELATIVE_PATH="broker.csv",
                    HTTP_X_SEQUENCE="1",
                    HTTP_X_SHA256=hashlib.sha256(b"data").hexdigest(),
                )
            self.assertEqual(response.status_code, 202)
            self.assertEqual(Job.objects.get(pk=job_id).state, Job.State.READY)
            self.assertEqual(
                (Path(directory) / "incoming" / str(job_id)).read_bytes(), b"data"
            )
            with patch.object(store_job, "delay") as enqueue:
                recover_pending_jobs.run()
            enqueue.assert_called_once_with(str(job_id))

    def test_later_job_waits_then_updates_active_version(self):
        """C가 먼저 실행돼도 B가 반영된 다음에 활성 버전이 된다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            incoming = Path(directory) / "incoming"
            incoming.mkdir()
            jobs = []
            for sequence, content in ((1, b"A"), (2, b"B"), (3, b"C")):
                job = Job.objects.create(
                    equipment_id="eqA",
                    relative_path="ordered.csv",
                    sequence=sequence,
                    sha256=hashlib.sha256(content).hexdigest(),
                    state=Job.State.READY,
                )
                (incoming / str(job.id)).write_bytes(content)
                jobs.append(job)
            store_job.run(str(jobs[0].id))
            store_job.run(str(jobs[2].id))
            jobs[2].refresh_from_db()
            self.assertEqual(jobs[2].state, Job.State.READY)
            file_state = EquipmentFile.objects.get(
                equipment_id="eqA", relative_path="ordered.csv"
            )
            self.assertEqual(file_state.last_sequence, 1)
            with patch.object(store_job, "delay") as enqueue:
                recover_pending_jobs.run()
            self.assertEqual(
                {call.args[0] for call in enqueue.call_args_list},
                {str(jobs[1].id), str(jobs[2].id)},
            )
            store_job.run(str(jobs[1].id))
            store_job.run(str(jobs[2].id))
            file_state.refresh_from_db()
            jobs[2].refresh_from_db()
            self.assertEqual(file_state.last_sequence, 3)
            self.assertEqual(file_state.active_version_id, jobs[2].resolved_version_id)
            store_job.run(str(jobs[1].id))
            file_state.refresh_from_db()
            self.assertEqual(file_state.active_version_id, jobs[2].resolved_version_id)
