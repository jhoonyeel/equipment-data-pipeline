import hashlib
import logging
import time
import uuid
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import AgentIncident, EquipmentFile, FileEvent, FileVersion, Job
from .recovery_files import find_verified_version, has_server_copy

logger = logging.getLogger(__name__)


def _remove_empty_job_dir(path, job_id, cutoff):
    if path.stat().st_mtime > cutoff:
        return
    with transaction.atomic():
        job = Job.objects.select_for_update().filter(pk=job_id).first()
        if job and job.state in (Job.State.RECEIVING, Job.State.PROCESSING):
            return
        try:
            path.rmdir()
        except OSError:
            # 다른 파일이나 시도가 있으면 다음 검사에 맡긴다.
            pass


@shared_task(bind=True, max_retries=None)
def store_job(self, job_id):
    source = settings.DATA_ROOT / "incoming" / str(job_id)
    attempt_id = uuid.uuid4()
    destination = (
        settings.DATA_ROOT / "versions" / "attempts" / str(job_id) / str(attempt_id)
    )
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
            if job.kind == "delete":
                FileEvent.objects.get_or_create(job=job, defaults={"kind": "deleted"})
                equipment_file.active_version = None
                equipment_file.last_sequence = job.sequence
                equipment_file.save(update_fields=["active_version", "last_sequence"])
                job.state = Job.State.COMPLETE
                job.save(update_fields=["state"])
                return
            if job.kind == "create_missing":
                FileEvent.objects.get_or_create(job=job, defaults={"kind": "created"})
                equipment_file.last_sequence = job.sequence
                equipment_file.save(update_fields=["last_sequence"])
                job.state = Job.State.COMPLETE
                job.save(update_fields=["state"])
                return
            if not source.is_file():
                version = find_verified_version(job)
                if version is not None:
                    event_kind = (
                        job.event_kind
                        if job.event_kind != "auto"
                        else (
                            "modified"
                            if equipment_file.active_version_id
                            else "created"
                        )
                    )
                    FileEvent.objects.get_or_create(
                        job=job, defaults={"kind": event_kind}
                    )
                    job.resolved_version = version
                    job.state = Job.State.COMPLETE
                    job.error = ""
                    job.attempt_id = None
                    job.progress_at = timezone.now()
                    job.save(
                        update_fields=[
                            "resolved_version",
                            "state",
                            "error",
                            "attempt_id",
                            "progress_at",
                        ]
                    )
                    equipment_file.last_sequence = job.sequence
                    equipment_file.active_version = version
                    equipment_file.save(
                        update_fields=["last_sequence", "active_version"]
                    )
                    return
            successor_exists = Job.objects.filter(
                equipment_id=job.equipment_id,
                relative_path=job.relative_path,
                sequence__gt=job.sequence,
                state__in=(Job.State.READY, Job.State.RETRYING, Job.State.PROCESSING),
            ).exists()
            if (
                job.state == Job.State.RETRYING
                and successor_exists
                and job.failure_count >= settings.JOB_RETRY_LIMIT_WITH_SUCCESSOR
            ):
                job.state = Job.State.SKIPPED
                job.error = "후속 작업이 대기하는 동안 저장 재시도 한도를 초과했습니다."
                job.save(update_fields=["state", "error"])
                FileEvent.objects.get_or_create(job=job, defaults={"kind": "skipped"})
                equipment_file.last_sequence = job.sequence
                equipment_file.save(update_fields=["last_sequence"])
                return
            if not source.is_file():
                raise FileNotFoundError(f"수신 파일을 찾을 수 없습니다: {source}")
            job.state = Job.State.PROCESSING
            job.attempt_id = attempt_id
            job.progress_bytes = 0
            job.progress_at = timezone.now()
            job.save(
                update_fields=["state", "attempt_id", "progress_bytes", "progress_at"]
            )

        # 각 시도는 독립된 파일을 쓴다. 오래된 시도는 새 시도의 파일을 덮어쓸 수 없다.
        destination.parent.mkdir(parents=True, exist_ok=True)
        progress = 0
        last_update = time.monotonic()
        with source.open("rb") as reader, destination.open("xb") as writer:
            while chunk := reader.read(1024 * 1024):
                writer.write(chunk)
                progress += len(chunk)
                if (
                    time.monotonic() - last_update
                    >= settings.JOB_PROGRESS_INTERVAL_SECONDS
                ):
                    updated = Job.objects.filter(
                        pk=job_id, state=Job.State.PROCESSING, attempt_id=attempt_id
                    ).update(progress_bytes=progress, progress_at=timezone.now())
                    if not updated:
                        return
                    last_update = time.monotonic()

        with transaction.atomic():
            job = Job.objects.select_for_update().get(pk=job_id)
            if job.state != Job.State.PROCESSING or job.attempt_id != attempt_id:
                return
            equipment_file = EquipmentFile.objects.select_for_update().get(
                equipment_id=job.equipment_id, relative_path=job.relative_path
            )
            if job.sequence != equipment_file.last_sequence + 1:
                raise RuntimeError("작업의 파일별 반영 순서가 변경되었습니다.")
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
                version = FileVersion.objects.create(
                    job=job, stored_path=str(destination), sha256=job.sha256
                )
            event_kind = (
                job.event_kind
                if job.event_kind != "auto"
                else ("modified" if equipment_file.active_version_id else "created")
            )
            FileEvent.objects.get_or_create(job=job, defaults={"kind": event_kind})
            job.resolved_version = version
            job.state = Job.State.COMPLETE
            job.error = ""
            job.progress_bytes = progress
            job.progress_at = timezone.now()
            job.save(
                update_fields=[
                    "resolved_version",
                    "state",
                    "error",
                    "progress_bytes",
                    "progress_at",
                ]
            )
            equipment_file.last_sequence = job.sequence
            equipment_file.active_version = version
            equipment_file.save(update_fields=["last_sequence", "active_version"])
    except OSError as exc:
        missing_source = isinstance(exc, FileNotFoundError) and not source.exists()
        with transaction.atomic():
            job = Job.objects.select_for_update().get(pk=job_id)
            if job.state == Job.State.PROCESSING and job.attempt_id != attempt_id:
                return
            if job.state not in (
                Job.State.READY,
                Job.State.RETRYING,
                Job.State.PROCESSING,
            ):
                return
            job.failure_count += 1
            job.error = str(exc)
            job.attempt_id = None
            agent_lost = (
                AgentIncident.objects.filter(
                    job_id=job.id, kind="snapshot_removed"
                ).exists()
                or AgentIncident.objects.filter(
                    equipment_id=job.equipment_id,
                    kind="local_state_lost",
                    created_at__gte=job.created_at,
                ).exists()
            )
            removed = missing_source and not has_server_copy(job_id, job) and agent_lost
            if removed:
                job.state = Job.State.LOST
                job.error = (
                    "Agent와 서버에 복구 가능한 사본이 없어 수집 내용이 손실됐습니다."
                )
                AgentIncident.objects.filter(
                    job_id=job.id, kind="snapshot_removed"
                ).update(confirmed_loss=True)
            else:
                job.state = Job.State.FAILED if missing_source else Job.State.RETRYING
            job.save(update_fields=["state", "attempt_id", "error", "failure_count"])
        if missing_source:
            raise
        logger.warning(
            "파일 저장에 실패해 재시도합니다. 작업 ID: %s", job_id, exc_info=True
        )
        raise self.retry(exc=exc, countdown=settings.STORAGE_RETRY_DELAY_SECONDS)

    # 다른 버전을 재사용한 경우 이 시도의 파일은 더 이상 필요 없다.
    if version.stored_path != str(destination):
        try:
            destination.unlink(missing_ok=True)
        except OSError:
            logger.warning(
                "중복 사본을 정리하지 못했습니다. 작업 ID: %s", job_id, exc_info=True
            )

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
    receive_cutoff = timezone.now() - timedelta(
        seconds=settings.RECEIVE_TIMEOUT_SECONDS
    )
    stale_condition = Q(receive_progress_at__lt=receive_cutoff) | Q(
        receive_progress_at__isnull=True, created_at__lt=receive_cutoff
    )
    stale_receives = Job.objects.filter(
        stale_condition, state=Job.State.RECEIVING
    ).values_list("id", flat=True)
    for job_id in stale_receives.iterator():
        with transaction.atomic():
            job = (
                Job.objects.select_for_update()
                .filter(stale_condition, pk=job_id, state=Job.State.RECEIVING)
                .first()
            )
            if job is None:
                continue
            received = settings.DATA_ROOT / "incoming" / str(job.id)
            if received.is_file():
                try:
                    digest = hashlib.sha256()
                    with received.open("rb") as payload:
                        for chunk in iter(lambda: payload.read(1024 * 1024), b""):
                            digest.update(chunk)
                    if digest.hexdigest() == job.sha256:
                        job.state = Job.State.READY
                        job.error = ""
                    else:
                        received.unlink()
                        job.state = Job.State.FAILED
                        job.error = (
                            "수신 파일의 해시가 일치하지 않아 재전송이 필요합니다."
                        )
                except OSError:
                    logger.warning(
                        "수신 파일을 확인하지 못했습니다. 작업 ID: %s",
                        job.id,
                        exc_info=True,
                    )
                    continue
            else:
                job.state = Job.State.FAILED
                job.error = "수신 진행이 중단되어 재전송이 필요합니다."
            if (
                job.state == Job.State.FAILED
                and not has_server_copy(job.id, job)
                and AgentIncident.objects.filter(
                    equipment_id=job.equipment_id,
                    kind="local_state_lost",
                    created_at__gte=job.created_at,
                ).exists()
            ):
                job.state = Job.State.LOST
                job.error = (
                    "Agent 로컬 기록과 서버 사본이 없어 수집 내용이 손실됐습니다."
                )
            job.receive_attempt_id = None
            job.save(update_fields=["state", "error", "receive_attempt_id"])
    cutoff = timezone.now() - timedelta(seconds=settings.JOB_STALE_SECONDS)
    Job.objects.filter(state=Job.State.PROCESSING, progress_at__lt=cutoff).update(
        state=Job.State.RETRYING,
        attempt_id=None,
        error="작업 진행이 중단되어 재시도합니다.",
    )
    for job in Job.objects.filter(state=Job.State.FAILED, kind="content").iterator():
        if (settings.DATA_ROOT / "incoming" / str(job.id)).is_file():
            continue
        file_state = EquipmentFile.objects.filter(
            equipment_id=job.equipment_id, relative_path=job.relative_path
        ).first()
        if job.sequence <= (file_state.last_sequence if file_state else 0):
            continue
        try:
            if find_verified_version(job):
                Job.objects.filter(pk=job.id, state=Job.State.FAILED).update(
                    state=Job.State.READY, error=""
                )
        except OSError:
            logger.warning(
                "서버 버전 파일을 확인하지 못했습니다: %s", job.id, exc_info=True
            )
    for job_id in (
        Job.objects.filter(state__in=(Job.State.READY, Job.State.RETRYING))
        .values_list("id", flat=True)
        .iterator()
    ):
        store_job.delay(str(job_id))


@shared_task
def cleanup_abandoned_receive_files():
    """현재 수신이 사용하지 않는 오래된 시도 파일을 정리한다."""
    root = settings.DATA_ROOT / "incoming" / "receiving"
    if not root.is_dir() or root.is_symlink():
        return
    cutoff = time.time() - settings.ATTEMPT_CLEANUP_MIN_AGE_SECONDS
    for job_dir in root.iterdir():
        try:
            job_id = UUID(job_dir.name)
            if (
                str(job_id) != job_dir.name
                or job_dir.is_symlink()
                or not job_dir.is_dir()
            ):
                continue
            for path in job_dir.iterdir():
                try:
                    attempt_id = UUID(path.name)
                    if (
                        str(attempt_id) != path.name
                        or path.is_symlink()
                        or not path.is_file()
                    ):
                        continue
                    if path.stat().st_mtime > cutoff:
                        continue
                    with transaction.atomic():
                        job = Job.objects.select_for_update().filter(pk=job_id).first()
                        if job is not None and (
                            job.state == Job.State.RECEIVING
                            and job.receive_attempt_id == attempt_id
                        ):
                            continue
                        if FileVersion.objects.filter(stored_path=str(path)).exists():
                            continue
                        path.unlink(missing_ok=True)
                except (OSError, ValueError):
                    logger.warning(
                        "수신 시도 파일 정리에 실패했습니다: %s", path, exc_info=True
                    )
            _remove_empty_job_dir(job_dir, job_id, cutoff)
        except (OSError, ValueError):
            logger.warning(
                "수신 시도 경로를 확인하지 못했습니다: %s", job_dir, exc_info=True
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
            if (
                str(job_id) != path.name
                or path.is_symlink()
                or not path.is_file()
                or path.stat().st_mtime > cutoff
            ):
                continue
            with transaction.atomic():
                job = Job.objects.select_for_update().filter(pk=job_id).first()
                if (
                    job is None or job.state == Job.State.COMPLETE
                ) and not FileVersion.objects.filter(stored_path=str(path)).exists():
                    path.unlink(missing_ok=True)
        except OSError:
            logger.warning(
                "완료된 작업의 임시 파일을 정리하지 못했습니다. 작업 ID: %s",
                job_id,
                exc_info=True,
            )


@shared_task
def cleanup_abandoned_attempt_files():
    """사용 중이거나 버전으로 보존된 파일을 제외한 오래된 시도 파일을 정리한다."""
    attempts_root = settings.DATA_ROOT / "versions" / "attempts"
    if not attempts_root.is_dir():
        return
    cutoff = time.time() - settings.ATTEMPT_CLEANUP_MIN_AGE_SECONDS

    for job_dir in attempts_root.iterdir():
        try:
            job_id = UUID(job_dir.name)
            if (
                str(job_id) != job_dir.name
                or job_dir.is_symlink()
                or not job_dir.is_dir()
            ):
                continue
            for attempt_file in job_dir.iterdir():
                try:
                    attempt_id = UUID(attempt_file.name)
                    if (
                        str(attempt_id) != attempt_file.name
                        or attempt_file.is_symlink()
                    ):
                        continue
                    if (
                        not attempt_file.is_file()
                        or attempt_file.stat().st_mtime > cutoff
                    ):
                        continue
                    # Worker의 권한 확인·버전 기록과 같은 작업 행으로 직렬화한다.
                    with transaction.atomic():
                        job = Job.objects.select_for_update().filter(pk=job_id).first()
                        if (
                            job is not None
                            and job.state == Job.State.PROCESSING
                            and job.attempt_id == attempt_id
                        ):
                            continue
                        if FileVersion.objects.filter(
                            stored_path=str(attempt_file)
                        ).exists():
                            continue
                        attempt_file.unlink(missing_ok=True)
                except ValueError:
                    continue
                except OSError:
                    logger.warning(
                        "이전 시도의 파일을 정리하지 못했습니다. 파일: %s",
                        attempt_file,
                        exc_info=True,
                    )
            _remove_empty_job_dir(job_dir, job_id, cutoff)
        except ValueError:
            continue
        except OSError:
            logger.warning(
                "이전 시도의 디렉터리를 확인하지 못했습니다. 경로: %s",
                job_dir,
                exc_info=True,
            )
