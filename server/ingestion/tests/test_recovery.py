import hashlib
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, current_thread
from unittest.mock import patch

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
from django.utils import timezone
from kombu.exceptions import OperationalError

from ..models import EquipmentFile, FileEvent, FileVersion, Job, SkippedSequence
from ..tasks import (
    cleanup_abandoned_receive_files,
    recover_pending_jobs,
    store_job,
)


@override_settings(AGENT_CREDENTIALS={"eqA": "test-agent-eqA"})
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


@override_settings(AGENT_CREDENTIALS={"eqA": "test-agent-eqA"})
class OrderedRecoveryTests(TestCase):
    def test_receive_cleanup_preserves_active_and_unknown_jobs(self):
        """진행 중인 수신은 보호하고 오래된 이전·기록 없는 시도를 정리한다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(
                DATA_ROOT=Path(directory), ATTEMPT_CLEANUP_MIN_AGE_SECONDS=0
            ),
        ):
            current_attempt = uuid.uuid4()
            job = Job.objects.create(
                equipment_id="eqA",
                relative_path="cleanup.csv",
                sequence=1,
                sha256=hashlib.sha256(b"B").hexdigest(),
                state=Job.State.RECEIVING,
                receive_attempt_id=current_attempt,
                receive_progress_at=timezone.now(),
            )
            job_dir = Path(directory) / "incoming" / "receiving" / str(job.id)
            job_dir.mkdir(parents=True)
            active = job_dir / str(current_attempt)
            old = job_dir / str(uuid.uuid4())
            active.write_bytes(b"active")
            old.write_bytes(b"old")
            unknown_dir = job_dir.parent / str(uuid.uuid4())
            unknown_dir.mkdir()
            unknown = unknown_dir / str(uuid.uuid4())
            unknown.write_bytes(b"unknown")
            cleanup_abandoned_receive_files.run()
            self.assertTrue(active.exists())
            self.assertFalse(old.exists())
            self.assertFalse(unknown.exists())

    def test_stale_receiving_with_published_file_recovers_after_db_failure(self):
        """파일 이동 후 DB 기록이 실패해도 해시가 맞으면 다시 큐에 넣는다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            job = Job.objects.create(
                equipment_id="eqA",
                relative_path="received.csv",
                sequence=1,
                sha256=hashlib.sha256(b"B").hexdigest(),
                state=Job.State.RECEIVING,
                receive_attempt_id=uuid.uuid4(),
                receive_progress_at=timezone.now() - timedelta(seconds=901),
            )
            incoming = Path(directory) / "incoming" / str(job.id)
            incoming.parent.mkdir()
            incoming.write_bytes(b"B")
            with patch.object(store_job, "delay") as enqueue:
                recover_pending_jobs.run()
            job.refresh_from_db()
            self.assertEqual(job.state, Job.State.READY)
            enqueue.assert_called_once_with(str(job.id))
            self.assertEqual(incoming.read_bytes(), b"B")

    def test_stale_receiving_can_be_retransmitted(self):
        """수신이 정체되면 동일 작업의 사본을 다시 받을 수 있다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            job = Job.objects.create(
                equipment_id="eqA",
                relative_path="stalled.csv",
                sequence=1,
                sha256=hashlib.sha256(b"B").hexdigest(),
                state=Job.State.RECEIVING,
                receive_attempt_id=uuid.uuid4(),
                receive_progress_at=timezone.now() - timedelta(seconds=901),
            )
            with patch.object(store_job, "delay"):
                recover_pending_jobs.run()
            job.refresh_from_db()
            self.assertEqual(job.state, Job.State.FAILED)
            with patch.object(store_job, "delay"):
                response = self.client.post(
                    "/api/jobs/",
                    {"file": SimpleUploadedFile("snapshot", b"B")},
                    HTTP_HOST="localhost",
                    HTTP_X_AGENT_KEY="test-agent-eqA",
                    HTTP_X_JOB_ID=str(job.id),
                    HTTP_X_EQUIPMENT_ID="eqA",
                    HTTP_X_RELATIVE_PATH="stalled.csv",
                    HTTP_X_SEQUENCE="1",
                    HTTP_X_SHA256=job.sha256,
                )
            self.assertEqual(response.status_code, 202)
            job.refresh_from_db()
            self.assertEqual(job.state, Job.State.READY)
            self.assertEqual(
                (Path(directory) / "incoming" / str(job.id)).read_bytes(), b"B"
            )

    def test_active_receiving_does_not_expire(self):
        """진행 중인 수신은 오래된 작업 생성 시각만으로 회수하지 않는다."""
        job = Job.objects.create(
            equipment_id="eqA",
            relative_path="active.csv",
            sequence=1,
            sha256=hashlib.sha256(b"B").hexdigest(),
            state=Job.State.RECEIVING,
            receive_attempt_id=uuid.uuid4(),
            receive_progress_at=timezone.now(),
        )
        with patch.object(store_job, "delay"):
            recover_pending_jobs.run()
        job.refresh_from_db()
        self.assertEqual(job.state, Job.State.RECEIVING)

    def test_legacy_receiving_without_progress_is_recovered_after_timeout(self):
        """이전 버전의 수신 작업도 생성 시각을 기준으로 복구한다."""
        job = Job.objects.create(
            equipment_id="eqA",
            relative_path="legacy.csv",
            sequence=1,
            sha256=hashlib.sha256(b"B").hexdigest(),
            state=Job.State.RECEIVING,
        )
        Job.objects.filter(pk=job.pk).update(
            created_at=timezone.now() - timedelta(seconds=901)
        )
        with patch.object(store_job, "delay"):
            recover_pending_jobs.run()
        job.refresh_from_db()
        self.assertEqual(job.state, Job.State.FAILED)

    def test_expired_upload_cannot_publish(self):
        """늦게 끝난 이전 수신은 처리 준비 상태나 파일을 변경하지 못한다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            job_id = uuid.uuid4()

            def revoke(handler, file_size):
                Job.objects.filter(pk=job_id).update(
                    state=Job.State.FAILED, receive_attempt_id=None
                )

            with patch(
                "ingestion.views.ReceiveProgressHandler.file_complete",
                autospec=True,
                side_effect=revoke,
            ):
                response = self.client.post(
                    "/api/jobs/",
                    {"file": SimpleUploadedFile("snapshot", b"old")},
                    HTTP_HOST="localhost",
                    HTTP_X_AGENT_KEY="test-agent-eqA",
                    HTTP_X_JOB_ID=str(job_id),
                    HTTP_X_EQUIPMENT_ID="eqA",
                    HTTP_X_RELATIVE_PATH="late.csv",
                    HTTP_X_SEQUENCE="1",
                    HTTP_X_SHA256=hashlib.sha256(b"old").hexdigest(),
                )
            self.assertEqual(response.status_code, 202)
            self.assertEqual(Job.objects.get(pk=job_id).state, Job.State.FAILED)
            self.assertFalse((Path(directory) / "incoming" / str(job_id)).exists())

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
                "HTTP_X_AGENT_KEY": "test-agent-eqA",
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
                "HTTP_X_AGENT_KEY": "test-agent-eqA",
                "HTTP_X_EQUIPMENT_ID": "eqA",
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
                HTTP_X_AGENT_KEY="test-agent-eqA",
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
                HTTP_X_AGENT_KEY="test-agent-eqA",
                HTTP_X_EQUIPMENT_ID="eqA",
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
                    HTTP_X_AGENT_KEY="test-agent-eqA",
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
