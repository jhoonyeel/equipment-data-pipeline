import hashlib
import hmac
import logging
import re
import time
import uuid
from pathlib import PurePosixPath
from urllib.parse import unquote
from uuid import UUID

from django.conf import settings
from django.core.files.uploadhandler import FileUploadHandler, StopUpload
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from kombu.exceptions import OperationalError

from .models import EquipmentFile, FileEvent, Job, SkippedSequence
from .tasks import store_job

logger = logging.getLogger(__name__)


class ReceiveProgressHandler(FileUploadHandler):
    """업로드 중 진행 시각을 기록하고 권한이 회수된 수신을 중단한다."""

    def __init__(self, request, job_id, attempt_id):
        super().__init__(request)
        self.job_id = job_id
        self.attempt_id = attempt_id
        self.last_update = time.monotonic()

    def receive_data_chunk(self, raw_data, start):
        if (
            time.monotonic() - self.last_update
            >= settings.JOB_PROGRESS_INTERVAL_SECONDS
        ):
            updated = Job.objects.filter(
                pk=self.job_id,
                state=Job.State.RECEIVING,
                receive_attempt_id=self.attempt_id,
            ).update(receive_progress_at=timezone.now())
            if not updated:
                raise StopUpload(connection_reset=True)
            self.last_update = time.monotonic()
        return raw_data

    def file_complete(self, file_size):
        return None


def authorized(request):
    key = request.headers.get("X-Agent-Key", "")
    return bool(settings.AGENT_API_KEY) and hmac.compare_digest(
        key, settings.AGENT_API_KEY
    )


def job_response(job, code=200):
    missing_sequence = None
    retransmit = False
    if job.state in (Job.State.READY, Job.State.RETRYING):
        file_state = EquipmentFile.objects.filter(
            equipment_id=job.equipment_id, relative_path=job.relative_path
        ).first()
        next_sequence = (file_state.last_sequence if file_state else 0) + 1
        if next_sequence < job.sequence:
            previous = Job.objects.filter(
                equipment_id=job.equipment_id,
                relative_path=job.relative_path,
                sequence=next_sequence,
            ).first()
            if previous is None or previous.state == Job.State.FAILED:
                missing_sequence = next_sequence
    if job.state == Job.State.FAILED:
        file_state = EquipmentFile.objects.filter(
            equipment_id=job.equipment_id, relative_path=job.relative_path
        ).first()
        retransmit = (
            job.sequence > (file_state.last_sequence if file_state else 0)
            and not (settings.DATA_ROOT / "incoming" / str(job.id)).exists()
        )
    return JsonResponse(
        {
            "id": str(job.id),
            "state": job.state,
            "error": job.error,
            "version_id": job.resolved_version_id,
            "missing_sequence": missing_sequence,
            "retransmit": retransmit,
            "progress_bytes": job.progress_bytes,
            "progress_at": job.progress_at.isoformat() if job.progress_at else None,
        },
        status=code,
    )


@csrf_exempt
@require_http_methods(["POST"])
def submit(request):
    if not authorized(request):
        return JsonResponse({"error": "Agent 인증에 실패했습니다."}, status=401)
    try:
        job_id = UUID(request.headers["X-Job-Id"])
        equipment = request.headers["X-Equipment-Id"]
        relative = unquote(
            request.headers["X-Relative-Path"], encoding="utf-8", errors="strict"
        )
        sequence = int(request.headers["X-Sequence"])
        expected = request.headers["X-SHA256"].lower()
        path = PurePosixPath(relative)
        if (
            not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", equipment)
            or not relative
            or path.is_absolute()
            or ".." in path.parts
            or "\\" in relative
            or "\x00" in relative
            or sequence < 1
            or not re.fullmatch(r"[0-9a-f]{64}", expected)
        ):
            raise ValueError("요청의 작업 정보가 올바르지 않습니다.")
    except (KeyError, ValueError):
        return JsonResponse(
            {"error": "요청의 작업 정보가 올바르지 않습니다."}, status=400
        )

    receive_attempt_id = uuid.uuid4()
    with transaction.atomic():
        file_state, _ = EquipmentFile.objects.get_or_create(
            equipment_id=equipment, relative_path=relative
        )
        file_state = EquipmentFile.objects.select_for_update().get(pk=file_state.pk)
        job, created = Job.objects.get_or_create(
            id=job_id,
            defaults={
                "equipment_id": equipment,
                "relative_path": relative,
                "sequence": sequence,
                "sha256": expected,
                "receive_attempt_id": receive_attempt_id,
                "receive_progress_at": timezone.now(),
            },
        )
        if created and (
            sequence <= file_state.last_sequence
            or Job.objects.filter(
                equipment_id=equipment, relative_path=relative, sequence=sequence
            )
            .exclude(pk=job_id)
            .exists()
        ):
            job.delete()
            return JsonResponse(
                {"error": "이미 사용된 파일 순서 번호입니다."}, status=409
            )
        retry_receiving = (
            not created
            and job.state == Job.State.FAILED
            and not (settings.DATA_ROOT / "incoming" / str(job.id)).exists()
            and sequence > file_state.last_sequence
            and (job.equipment_id, job.relative_path, job.sequence, job.sha256)
            == (equipment, relative, sequence, expected)
        )
        if retry_receiving:
            job.state = Job.State.RECEIVING
            job.error = ""
            job.receive_attempt_id = receive_attempt_id
            job.receive_progress_at = timezone.now()
            job.save(
                update_fields=[
                    "state",
                    "error",
                    "receive_attempt_id",
                    "receive_progress_at",
                ]
            )
            created = True
    if not created:
        if (job.equipment_id, job.relative_path, job.sequence, job.sha256) != (
            equipment,
            relative,
            sequence,
            expected,
        ):
            return JsonResponse(
                {"error": "같은 작업 ID의 기존 정보와 일치하지 않습니다."}, status=409
            )
        return job_response(job, 200 if job.state == Job.State.COMPLETE else 202)

    incoming = settings.DATA_ROOT / "incoming"
    temporary = incoming / "receiving" / str(job.id) / str(receive_attempt_id)
    destination = incoming / str(job.id)
    temporary.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    try:
        request.upload_handlers.insert(
            0, ReceiveProgressHandler(request, job.id, receive_attempt_id)
        )
        uploaded = request.FILES["file"]
        last_update = time.monotonic()
        with temporary.open("wb") as target:
            for chunk in uploaded.chunks():
                digest.update(chunk)
                target.write(chunk)
                if (
                    time.monotonic() - last_update
                    >= settings.JOB_PROGRESS_INTERVAL_SECONDS
                ):
                    updated = Job.objects.filter(
                        pk=job.pk,
                        state=Job.State.RECEIVING,
                        receive_attempt_id=receive_attempt_id,
                    ).update(receive_progress_at=timezone.now())
                    if not updated:
                        raise ValueError("수신 시도의 권한이 만료됐습니다.")
                    last_update = time.monotonic()
        if digest.hexdigest() != expected:
            raise ValueError("수신한 파일의 해시가 예상 값과 일치하지 않습니다.")
    except (KeyError, OSError, ValueError) as exc:
        temporary.unlink(missing_ok=True)
        updated = Job.objects.filter(
            pk=job.pk, state=Job.State.RECEIVING, receive_attempt_id=receive_attempt_id
        ).update(state=Job.State.FAILED, error=str(exc), receive_attempt_id=None)
        if not updated:
            job.refresh_from_db()
            return job_response(job, 202)
        return JsonResponse({"error": "파일 수신에 실패했습니다."}, status=400)
    with transaction.atomic():
        job = Job.objects.select_for_update().get(pk=job.pk)
        if (
            job.state != Job.State.RECEIVING
            or job.receive_attempt_id != receive_attempt_id
        ):
            temporary.unlink(missing_ok=True)
            return job_response(job, 202)
        temporary.replace(destination)
        job.state = Job.State.READY
        job.receive_attempt_id = None
        job.save(update_fields=["state", "receive_attempt_id"])
    try:
        store_job.delay(str(job.id))
    except OperationalError:
        # DB의 준비 상태를 남겨 두면 Broker 복구 후 스케줄러가 재등록한다.
        logger.warning(
            "작업을 큐에 등록하지 못했습니다. 작업 ID: %s", job.id, exc_info=True
        )
    job.refresh_from_db()
    return job_response(job, 202)


@require_http_methods(["GET"])
def status(request, job_id):
    if not authorized(request):
        return JsonResponse({"error": "Agent 인증에 실패했습니다."}, status=401)
    try:
        return job_response(Job.objects.get(pk=job_id))
    except Job.DoesNotExist:
        return JsonResponse({"error": "해당 작업을 찾을 수 없습니다."}, status=404)


@csrf_exempt
@require_http_methods(["POST"])
def skip_missing(request, job_id):
    """Agent에 이전 사본이 없을 때 서버가 안전하게 건너뛸 수 있는지 확인한다."""
    if not authorized(request):
        return JsonResponse({"error": "Agent 인증에 실패했습니다."}, status=401)
    try:
        sequence = int(request.POST["sequence"])
        successor = Job.objects.get(pk=job_id)
    except (KeyError, ValueError, Job.DoesNotExist):
        return JsonResponse(
            {"error": "작업 또는 순서 번호가 올바르지 않습니다."}, status=400
        )
    with transaction.atomic():
        file_state = EquipmentFile.objects.select_for_update().get(
            equipment_id=successor.equipment_id, relative_path=successor.relative_path
        )
        if sequence <= file_state.last_sequence:
            return JsonResponse({"state": "resolved"})
        if sequence != file_state.last_sequence + 1 or successor.sequence <= sequence:
            return JsonResponse(
                {"error": "다음 순서의 후속 작업이 아닙니다."}, status=409
            )
        previous = Job.objects.filter(
            equipment_id=successor.equipment_id,
            relative_path=successor.relative_path,
            sequence=sequence,
        ).first()
        if previous is not None and (
            previous.state != Job.State.FAILED
            or (settings.DATA_ROOT / "incoming" / str(previous.id)).is_file()
        ):
            return JsonResponse({"state": "waiting"}, status=202)
        SkippedSequence.objects.get_or_create(
            equipment_file=file_state,
            sequence=sequence,
            defaults={"reason": "서버와 Agent에 재전송 가능한 사본이 없습니다."},
        )
        if previous is not None:
            Job.objects.filter(pk=previous.pk, state=Job.State.FAILED).update(
                state=Job.State.SKIPPED
            )
            FileEvent.objects.get_or_create(job=previous, defaults={"kind": "skipped"})
        file_state.last_sequence = sequence
        file_state.save(update_fields=["last_sequence"])
    return JsonResponse({"state": "skipped"})
