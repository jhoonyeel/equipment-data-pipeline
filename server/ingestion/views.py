import hashlib
import hmac
import logging
import re
from pathlib import PurePosixPath
from urllib.parse import unquote
from uuid import UUID

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from kombu.exceptions import OperationalError

from .models import Job
from .tasks import store_job

logger = logging.getLogger(__name__)


def authorized(request):
    key = request.headers.get("X-Agent-Key", "")
    return bool(settings.AGENT_API_KEY) and hmac.compare_digest(
        key, settings.AGENT_API_KEY
    )


def job_response(job, code=200):
    return JsonResponse(
        {
            "id": str(job.id),
            "state": job.state,
            "error": job.error,
            "version_id": job.resolved_version_id,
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

    job, created = Job.objects.get_or_create(
        id=job_id,
        defaults={
            "equipment_id": equipment,
            "relative_path": relative,
            "sequence": sequence,
            "sha256": expected,
        },
    )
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

    temporary = settings.DATA_ROOT / "incoming" / str(job.id)
    temporary.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    try:
        uploaded = request.FILES["file"]
        with temporary.open("wb") as target:
            for chunk in uploaded.chunks():
                digest.update(chunk)
                target.write(chunk)
        if digest.hexdigest() != expected:
            raise ValueError("수신한 파일의 해시가 예상 값과 일치하지 않습니다.")
    except (KeyError, OSError, ValueError) as exc:
        temporary.unlink(missing_ok=True)
        Job.objects.filter(pk=job.pk).update(state=Job.State.FAILED, error=str(exc))
        return JsonResponse({"error": "파일 수신에 실패했습니다."}, status=400)
    Job.objects.filter(pk=job.pk).update(state=Job.State.READY)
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
