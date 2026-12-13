import logging
import os
import shutil
import time
from pathlib import Path
from uuid import UUID

from celery import shared_task
from django.conf import settings
from django.db import transaction

from .models import EquipmentFile, FileEvent, FileVersion, Job

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=None)
def store_job(self, job_id):
    source = settings.DATA_ROOT / "incoming" / str(job_id)
    destination = settings.DATA_ROOT / "versions" / str(job_id)
    partial = destination.with_suffix(".partial")
    try:
        with transaction.atomic():
            job = Job.objects.select_for_update().get(pk=job_id)
            if job.state not in (Job.State.READY, Job.State.RETRYING):
                return
            equipment_file, _ = EquipmentFile.objects.get_or_create(
                equipment_id=job.equipment_id, relative_path=job.relative_path
            )
            # 같은 파일의 순서 확인과 버전 반영을 한 작업씩 결정한다.
            equipment_file = EquipmentFile.objects.select_for_update().get(
                pk=equipment_file.pk
            )
            if job.sequence > equipment_file.last_sequence + 1:
                return
            if job.sequence <= equipment_file.last_sequence:
                job.state = Job.State.FAILED
                job.error = "이미 반영된 순서 번호를 다른 작업에서 사용했습니다."
                job.save(update_fields=["state", "error"])
                return
            if not source.is_file():
                raise FileNotFoundError(f"수신 파일을 찾을 수 없습니다: {source}")
            existing_versions = FileVersion.objects.filter(
                job__equipment_id=job.equipment_id,
                job__relative_path=job.relative_path,
                sha256=job.sha256,
            ).order_by("id")
            version = next(
                (
                    candidate
                    for candidate in existing_versions
                    if Path(candidate.stored_path).is_file()
                ),
                None,
            )
            if version is None:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, partial)
                os.replace(partial, destination)
                version = FileVersion.objects.create(
                    job=job, stored_path=str(destination), sha256=job.sha256
                )
            FileEvent.objects.get_or_create(job=job, defaults={"kind": "created"})
            job.resolved_version = version
            job.state = Job.State.COMPLETE
            job.error = ""
            job.save(update_fields=["resolved_version", "state", "error"])
            equipment_file.last_sequence = job.sequence
            equipment_file.active_version = version
            equipment_file.save(update_fields=["last_sequence", "active_version"])
    except OSError as exc:
        # 부분 파일은 다음 시도가 덮어쓴다. 잠금 밖에서 지우면 다른 시도와 충돌한다.
        if isinstance(exc, FileNotFoundError) and not source.exists():
            Job.objects.filter(
                pk=job_id, state__in=(Job.State.READY, Job.State.RETRYING)
            ).update(state=Job.State.FAILED, error=str(exc))
            raise
        updated = Job.objects.filter(
            pk=job_id, state__in=(Job.State.READY, Job.State.RETRYING)
        ).update(state=Job.State.RETRYING, error=str(exc))
        if not updated:
            return
        logger.warning(
            "파일 저장에 실패해 재시도합니다. 작업 ID: %s", job_id, exc_info=True
        )
        raise self.retry(exc=exc, countdown=settings.STORAGE_RETRY_DELAY_SECONDS)

    # 저장 완료 이후의 임시 파일 정리 실패는 수집 실패와 구분한다.
    try:
        source.unlink(missing_ok=True)
    except OSError:
        logger.warning(
            "수집 완료 후 임시 파일을 정리하지 못했습니다. 작업 ID: %s",
            job_id,
            exc_info=True,
        )


@shared_task
def recover_pending_jobs():
    """DB에 남은 준비·재시도 작업을 큐에 다시 등록한다."""
    for job_id in (
        Job.objects.filter(state__in=(Job.State.READY, Job.State.RETRYING))
        .values_list("id", flat=True)
        .iterator()
    ):
        store_job.delay(str(job_id))


@shared_task
def cleanup_completed_incoming_files():
    """저장이 완료된 작업의 오래된 임시 수신 파일만 정리한다."""
    incoming = settings.DATA_ROOT / "incoming"
    if not incoming.exists():
        return

    cutoff = time.time() - settings.TEMP_CLEANUP_MIN_AGE_SECONDS
    for path in incoming.iterdir():
        try:
            job_id = UUID(path.name)
        except ValueError:
            continue

        try:
            if not path.is_file() or path.stat().st_mtime > cutoff:
                continue
            if Job.objects.filter(pk=job_id, state=Job.State.COMPLETE).exists():
                path.unlink(missing_ok=True)
        except OSError:
            logger.warning(
                "완료된 작업의 임시 파일을 정리하지 못했습니다. 작업 ID: %s",
                job_id,
                exc_info=True,
            )
