import hashlib
import os
import time
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from celery.exceptions import Retry
from django.conf import settings
from django.test import (
    TestCase,
    override_settings,
)
from django.utils import timezone

from ..models import FileEvent, FileVersion, Job
from ..tasks import (
    cleanup_abandoned_attempt_files,
    cleanup_completed_incoming_files,
    store_job,
)


@override_settings(AGENT_CREDENTIALS={"eqA": "test-agent-eqA"})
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


@override_settings(AGENT_CREDENTIALS={"eqA": "test-agent-eqA"})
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
            self.assertFalse(orphan.exists())
            self.assertEqual(final.read_bytes(), "보존해야 할 최종 내용".encode())

            completed = jobs[Job.State.COMPLETE]
            completed.refresh_from_db()
            self.assertEqual(completed.state, Job.State.COMPLETE)

            response = self.client.post(
                "/api/jobs/",
                HTTP_HOST="localhost",
                HTTP_X_AGENT_KEY="test-agent-eqA",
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


@override_settings(AGENT_CREDENTIALS={"eqA": "test-agent-eqA"})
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
            for path in (active, retained, recent):
                self.assertTrue(path.exists())
            self.assertFalse(unknown_file.exists())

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
