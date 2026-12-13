import hashlib
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.db import IntegrityError, transaction
from django.test import (
    TestCase,
    override_settings,
)
from django.utils import timezone

from ..models import EquipmentFile, FileEvent, FileVersion, Job
from ..tasks import (
    store_job,
)


@override_settings(AGENT_CREDENTIALS={"eqA": "test-agent-eqA"})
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


@override_settings(AGENT_CREDENTIALS={"eqA": "test-agent-eqA"})
class VersionDeduplicationTests(TestCase):
    def test_recreated_content_does_not_reuse_corrupted_version(self):
        """삭제 후 동일 내용이 와도 실제 내용이 손상된 버전은 활성화하지 않는다."""
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            incoming = Path(directory) / "incoming"
            incoming.mkdir()
            digest = hashlib.sha256(b"A").hexdigest()
            original = Job.objects.create(
                equipment_id="eqA",
                relative_path="a.csv",
                sequence=1,
                sha256=digest,
                state=Job.State.READY,
            )
            (incoming / str(original.id)).write_bytes(b"A")
            store_job.run(str(original.id))
            original.refresh_from_db()
            original_version = original.resolved_version
            Path(original_version.stored_path).write_bytes(b"corrupted")
            deleted = Job.objects.create(
                equipment_id="eqA",
                relative_path="a.csv",
                sequence=2,
                sha256="",
                kind="delete",
                state=Job.State.READY,
            )
            store_job.run(str(deleted.id))
            recreated = Job.objects.create(
                equipment_id="eqA",
                relative_path="a.csv",
                sequence=3,
                sha256=digest,
                event_kind="created",
                state=Job.State.READY,
            )
            (incoming / str(recreated.id)).write_bytes(b"A")
            store_job.run(str(recreated.id))
            recreated.refresh_from_db()
            item = EquipmentFile.objects.get(equipment_id="eqA", relative_path="a.csv")
            self.assertEqual(recreated.state, Job.State.COMPLETE)
            self.assertNotEqual(recreated.resolved_version_id, original_version.id)
            self.assertEqual(item.active_version_id, recreated.resolved_version_id)
            self.assertEqual(
                Path(recreated.resolved_version.stored_path).read_bytes(), b"A"
            )
            self.assertEqual(
                Path(original_version.stored_path).read_bytes(), b"corrupted"
            )
            self.assertEqual(FileEvent.objects.get(job=recreated).kind, "created")
            self.assertEqual(FileVersion.objects.count(), 2)

    def test_unreadable_existing_version_does_not_block_new_copy(self):
        from unittest.mock import patch

        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            incoming = Path(directory) / "incoming"
            incoming.mkdir()
            digest = hashlib.sha256(b"A").hexdigest()
            old = Job.objects.create(
                equipment_id="eqA",
                relative_path="a.csv",
                sequence=1,
                sha256=digest,
                state=Job.State.READY,
            )
            (incoming / str(old.id)).write_bytes(b"A")
            store_job.run(str(old.id))
            old.refresh_from_db()
            old_path = Path(old.resolved_version.stored_path)
            new = Job.objects.create(
                equipment_id="eqA",
                relative_path="a.csv",
                sequence=2,
                sha256=digest,
                state=Job.State.READY,
            )
            (incoming / str(new.id)).write_bytes(b"A")
            real_open = Path.open

            def open_file(path, *args, **kwargs):
                if path == old_path and args and args[0] == "rb":
                    raise PermissionError("기존 버전 읽기 실패")
                return real_open(path, *args, **kwargs)

            with (
                patch.object(Path, "open", autospec=True, side_effect=open_file),
                self.assertLogs("ingestion.recovery_files", level="WARNING"),
            ):
                store_job.run(str(new.id))
            new.refresh_from_db()
            self.assertEqual(new.state, Job.State.COMPLETE)
            self.assertNotEqual(new.resolved_version_id, old.resolved_version_id)
            self.assertEqual(Path(new.resolved_version.stored_path).read_bytes(), b"A")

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
            self.assertEqual(
                list(FileEvent.objects.order_by("id").values_list("kind", flat=True)),
                ["created", "modified", "modified"],
            )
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
                HTTP_X_AGENT_KEY="test-agent-eqA",
                HTTP_X_EQUIPMENT_ID="eqA",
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


@override_settings(AGENT_CREDENTIALS={"eqA": "test-agent-eqA"})
class MissingIncomingVersionRecoveryTests(TestCase):
    def test_matching_verified_version_resolves_missing_incoming_in_order(self):
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            content = b"original"
            incoming = Path(directory) / "incoming"
            incoming.mkdir()
            first = Job.objects.create(
                equipment_id="eqA",
                relative_path="file.csv",
                sequence=1,
                sha256=hashlib.sha256(content).hexdigest(),
                state=Job.State.READY,
            )
            (incoming / str(first.id)).write_bytes(content)
            store_job.run(str(first.id))
            first.refresh_from_db()
            recovered = Job.objects.create(
                equipment_id="eqA",
                relative_path="file.csv",
                sequence=2,
                sha256=first.sha256,
                state=Job.State.READY,
            )
            later = Job.objects.create(
                equipment_id="eqA",
                relative_path="file.csv",
                sequence=3,
                sha256=first.sha256,
                state=Job.State.READY,
            )
            store_job.run(str(later.id))
            later.refresh_from_db()
            self.assertEqual(later.state, Job.State.READY)
            store_job.run(str(recovered.id))
            store_job.run(str(recovered.id))
            recovered.refresh_from_db()
            self.assertEqual(recovered.state, Job.State.COMPLETE)
            self.assertEqual(recovered.resolved_version_id, first.resolved_version_id)
            self.assertEqual(FileEvent.objects.filter(job=recovered).count(), 1)
            store_job.run(str(later.id))
            later.refresh_from_db()
            self.assertEqual(later.state, Job.State.COMPLETE)
            file_state = EquipmentFile.objects.get(
                equipment_id="eqA", relative_path="file.csv"
            )
            self.assertEqual(file_state.last_sequence, 3)
            self.assertEqual(file_state.active_version_id, first.resolved_version_id)
            self.assertEqual(FileVersion.objects.count(), 1)

    def test_corrupted_version_is_not_reused(self):
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            content = b"expected"
            old = Job.objects.create(
                equipment_id="eqA",
                relative_path="file.csv",
                sequence=1,
                sha256=hashlib.sha256(content).hexdigest(),
                state=Job.State.COMPLETE,
            )
            path = Path(directory) / "version"
            path.write_bytes(b"corrupted")
            version = FileVersion.objects.create(
                job=old, stored_path=str(path), sha256=old.sha256
            )
            EquipmentFile.objects.create(
                equipment_id="eqA",
                relative_path="file.csv",
                last_sequence=1,
                active_version=version,
            )
            new = Job.objects.create(
                equipment_id="eqA",
                relative_path="file.csv",
                sequence=2,
                sha256=old.sha256,
                state=Job.State.READY,
            )
            with self.assertRaises(FileNotFoundError):
                store_job.run(str(new.id))
            new.refresh_from_db()
            self.assertEqual(new.state, Job.State.FAILED)
            self.assertIsNone(new.resolved_version_id)
            self.assertEqual(
                EquipmentFile.objects.get(
                    equipment_id="eqA", relative_path="file.csv"
                ).last_sequence,
                1,
            )

    def test_other_equipment_or_path_is_not_used_for_missing_incoming(self):
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            content = b"same"
            old = Job.objects.create(
                equipment_id="eqB",
                relative_path="file.csv",
                sequence=1,
                sha256=hashlib.sha256(content).hexdigest(),
                state=Job.State.COMPLETE,
            )
            path = Path(directory) / "version"
            path.write_bytes(content)
            FileVersion.objects.create(
                job=old, stored_path=str(path), sha256=old.sha256
            )
            new = Job.objects.create(
                equipment_id="eqA",
                relative_path="file.csv",
                sequence=1,
                sha256=old.sha256,
                state=Job.State.READY,
            )
            with self.assertRaises(FileNotFoundError):
                store_job.run(str(new.id))
            new.refresh_from_db()
            self.assertEqual(new.state, Job.State.FAILED)
            self.assertIsNone(new.resolved_version_id)

    def test_failed_job_is_rescheduled_if_verified_version_is_available(self):
        from unittest.mock import patch

        from ..tasks import recover_pending_jobs

        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            content = b"known"
            old = Job.objects.create(
                equipment_id="eqA",
                relative_path="file.csv",
                sequence=1,
                sha256=hashlib.sha256(content).hexdigest(),
                state=Job.State.COMPLETE,
            )
            path = Path(directory) / "version"
            path.write_bytes(content)
            version = FileVersion.objects.create(
                job=old, stored_path=str(path), sha256=old.sha256
            )
            EquipmentFile.objects.create(
                equipment_id="eqA",
                relative_path="file.csv",
                last_sequence=1,
                active_version=version,
            )
            new = Job.objects.create(
                equipment_id="eqA",
                relative_path="file.csv",
                sequence=2,
                sha256=old.sha256,
                state=Job.State.FAILED,
            )
            response = self.client.get(
                f"/api/jobs/{new.id}/",
                HTTP_HOST="localhost",
                HTTP_X_AGENT_KEY="test-agent-eqA",
                HTTP_X_EQUIPMENT_ID="eqA",
            )
            self.assertTrue(response.json()["server_recovery"])
            self.assertFalse(response.json()["retransmit"])
            successor = Job.objects.create(
                equipment_id="eqA",
                relative_path="file.csv",
                sequence=3,
                sha256=old.sha256,
                state=Job.State.READY,
            )
            skip = self.client.post(
                f"/api/jobs/{successor.id}/skip-missing/",
                {"sequence": 2},
                HTTP_HOST="localhost",
                HTTP_X_AGENT_KEY="test-agent-eqA",
                HTTP_X_EQUIPMENT_ID="eqA",
            )
            self.assertEqual(skip.json()["state"], "waiting")
            with patch.object(store_job, "delay") as enqueue:
                recover_pending_jobs.run()
            new.refresh_from_db()
            self.assertEqual(new.state, Job.State.READY)
            enqueue.assert_any_call(str(new.id))
            store_job.run(str(new.id))
            new.refresh_from_db()
            self.assertEqual(new.state, Job.State.COMPLETE)
            self.assertEqual(new.resolved_version_id, version.id)
