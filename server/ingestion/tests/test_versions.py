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
