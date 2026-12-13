import hashlib
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from celery.exceptions import Retry
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import OperationalError as DatabaseError
from django.db import close_old_connections
from django.test import (
    TestCase,
    TransactionTestCase,
    override_settings,
    skipUnlessDBFeature,
)
from kombu.exceptions import OperationalError

from .models import EquipmentFile, FileEvent, FileVersion, Job
from .tasks import cleanup_completed_incoming_files, recover_pending_jobs, store_job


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

            with (
                patch(
                    "ingestion.tasks.shutil.copyfile", side_effect=OSError("저장 실패")
                ),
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
            self.assertEqual(len(list((Path(directory) / "versions").iterdir())), 2)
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
            self.assertEqual(job.state, Job.State.READY)
            self.assertEqual(FileVersion.objects.count(), 0)
            self.assertTrue(incoming.exists())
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
