import logging
import os
import shutil
import time
from uuid import UUID

from celery import shared_task
from django.conf import settings
from django.db import transaction

from .models import FileEvent, FileVersion, Job

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=None)
def store_job(self, job_id):
    with transaction.atomic():
        job = Job.objects.select_for_update().get(pk=job_id)
        if job.state not in (Job.State.READY, Job.State.RETRYING):
            return
        job.state = Job.State.PROCESSING
        job.save(update_fields=["state"])
    source = settings.DATA_ROOT / "incoming" / str(job.id)
    destination = settings.DATA_ROOT / "versions" / str(job.id)
    partial = destination.with_suffix(".partial")
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, partial)
        os.replace(partial, destination)
        with transaction.atomic():
            job = Job.objects.select_for_update().get(pk=job_id)
            FileVersion.objects.get_or_create(
                job=job,
                defaults={"stored_path": str(destination), "sha256": job.sha256},
            )
            FileEvent.objects.get_or_create(job=job, defaults={"kind": "created"})
            job.state = Job.State.COMPLETE
            job.error = ""
            job.save(update_fields=["state", "error"])
    except OSError as exc:
        try:
            partial.unlink(missing_ok=True)
        except OSError:
            logger.warning(
                "미완성 최종 파일 정리에 실패했습니다. 작업 ID: %s",
                job_id,
                exc_info=True,
            )
        if isinstance(exc, FileNotFoundError) and not source.exists():
            Job.objects.filter(pk=job_id).update(state=Job.State.FAILED, error=str(exc))
            raise
        Job.objects.filter(pk=job_id).update(state=Job.State.RETRYING, error=str(exc))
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
