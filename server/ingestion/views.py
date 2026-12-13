import hashlib
import hmac
import json
import logging
import re
import secrets
import time
import uuid
from pathlib import Path, PurePosixPath
from urllib.parse import unquote
from uuid import UUID

from django.conf import settings
from django.core.files.uploadhandler import FileUploadHandler, StopUpload
from django.db import transaction
from django.db.models import Max, OuterRef, Subquery
from django.http import FileResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from kombu.exceptions import OperationalError

from .models import (
    AgentIncident,
    AgentStatus,
    EquipmentFile,
    FileEvent,
    FileVersion,
    Job,
    RollbackEvent,
    SkippedSequence,
)
from .recovery_files import has_server_copy
from .tasks import store_job

logger = logging.getLogger(__name__)
MAX_DATABASE_ID = 9223372036854775807


def parse_uuid(value):
    """JSON 요청의 식별자는 UUID 문자열만 허용한다."""
    if not isinstance(value, str):
        raise TypeError("UUID는 문자열이어야 합니다.")
    return UUID(value)


def operator_session(request):
    csrf = request.session.get("dashboard_csrf")
    return {"csrf": csrf} if csrf else None


def operator_authorized(request):
    key = request.headers.get("X-Operator-Key", "")
    if key and settings.OPERATOR_API_KEY and hmac.compare_digest(key, settings.OPERATOR_API_KEY):
        return True
    session = operator_session(request)
    if not session:
        return False
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        token = request.headers.get("X-CSRF-Token", "")
        return bool(token and hmac.compare_digest(token, session["csrf"]))
    return True


@csrf_exempt
@require_http_methods(["GET", "POST", "DELETE"])
def dashboard_session(request):
    if request.method == "GET":
        session = operator_session(request)
        if not session:
            return JsonResponse({"error": "로그인이 필요합니다."}, status=401)
        return JsonResponse({"username": "operator", "csrf": session["csrf"]})
    if request.method == "DELETE":
        if not operator_authorized(request):
            return JsonResponse({"error": "인증에 실패했습니다."}, status=401)
        request.session.flush()
        return JsonResponse({"ok": True})
    try:
        data = json.loads(request.body)
        username, password = data["username"], data["password"]
        if not isinstance(username, str) or not isinstance(password, str):
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"error": "로그인 정보를 확인하세요."}, status=400)
    if username != "operator" or not settings.DASHBOARD_PASSWORD or not hmac.compare_digest(password.encode(), settings.DASHBOARD_PASSWORD.encode()):
        return JsonResponse({"error": "로그인 정보를 확인하세요."}, status=401)
    csrf = secrets.token_urlsafe(32)
    request.session.cycle_key()
    request.session["dashboard_csrf"] = csrf
    return JsonResponse({"username": username, "csrf": csrf})


@csrf_exempt
@require_http_methods(["POST"])
def agent_heartbeat(request):
    if not authorized(request):
        return JsonResponse({"error": "Agent 인증에 실패했습니다."}, status=401)
    try:
        data = json.loads(request.body)
        activity = data["activity"]
        failures = data.get("initial_failures", 0)
        local_counts = [data.get(name) for name in ("local_pending", "local_retrying", "local_failures")]
        if (activity not in ("collecting", "watching", "recovering", "error")
            or type(failures) is not int or not 0 <= failures <= 2147483647
            or any(value is not None and (type(value) is not int or not 0 <= value <= 2147483647) for value in local_counts)):
            raise ValueError()
    except (ValueError, TypeError, KeyError):
        return JsonResponse({"error": "상태 정보가 올바르지 않습니다."}, status=400)
    AgentStatus.objects.update_or_create(equipment_id=request.headers["X-Equipment-Id"], defaults={"last_seen": timezone.now(), "activity": activity, "initial_failures": failures, "local_pending": local_counts[0], "local_retrying": local_counts[1], "local_failures": local_counts[2]})
    return JsonResponse({"ok": True})


@require_http_methods(["GET"])
def dashboard_equipment(request):
    if not operator_authorized(request):
        return JsonResponse({"error": "운영자 인증에 실패했습니다."}, status=401)
    from datetime import timedelta
    equipments = set(settings.AGENT_CREDENTIALS) | set(EquipmentFile.objects.values_list("equipment_id", flat=True)) | set(AgentStatus.objects.values_list("equipment_id", flat=True))
    result = []
    for equipment in sorted(equipments):
        status = AgentStatus.objects.filter(pk=equipment).first()
        jobs = Job.objects.filter(equipment_id=equipment)
        last = FileEvent.objects.filter(job__equipment_id=equipment, job__state=Job.State.COMPLETE, job__kind="content").aggregate(value=Max("created_at"))["value"]
        result.append({"equipment": equipment, "online": bool(status and status.last_seen >= timezone.now() - timedelta(seconds=45)), "last_seen": status.last_seen.isoformat() if status else None, "activity": status.activity if status else None, "initial_failures": status.initial_failures if status else 0, "local_pending": status.local_pending if status else None, "local_retrying": status.local_retrying if status else None, "local_failures": status.local_failures if status else None, "pending": jobs.filter(state__in=[Job.State.RECEIVING, Job.State.READY, Job.State.PROCESSING]).count(), "retrying": jobs.filter(state=Job.State.RETRYING).count(), "failed": jobs.filter(state__in=[Job.State.FAILED, Job.State.LOST, Job.State.SKIPPED]).count(), "last_completed": last.isoformat() if last else None})
    return JsonResponse({"equipment": result})


def _files_with_source_state():
    # 활성 버전은 서버 롤백의 대상이며 장비 원본의 삭제 여부와는 별개다.
    last_event = FileEvent.objects.filter(
        job__equipment_id=OuterRef("equipment_id"),
        job__relative_path=OuterRef("relative_path"),
        job__state=Job.State.COMPLETE,
        job__sequence__lte=OuterRef("last_sequence"),
        kind__in=("created", "modified", "deleted"),
    ).order_by("-job__sequence", "-created_at").values("kind")[:1]
    return EquipmentFile.objects.annotate(source_event=Subquery(last_event))


def _file_payload(item):
    return {
        "id": item.id,
        "equipment": item.equipment_id,
        "path": item.relative_path,
        "active_version_id": item.active_version_id,
        "last_sequence": item.last_sequence,
        "source_state": (
            "deleted" if item.source_event == "deleted"
            else "present" if item.source_event in ("created", "modified")
            else "unknown"
        ),
    }


def _versions(item):
    return FileVersion.objects.filter(
        job__equipment_id=item.equipment_id, job__relative_path=item.relative_path
    ).order_by("created_at", "id")


@require_http_methods(["GET"])
def files(request):
    if not operator_authorized(request):
        return JsonResponse({"error": "운영자 인증에 실패했습니다."}, status=401)
    items = _files_with_source_state().order_by("equipment_id", "relative_path")
    if request.GET.get("equipment"):
        items = items.filter(equipment_id=request.GET["equipment"])
    return JsonResponse({"files": [_file_payload(item) for item in items]})


@require_http_methods(["GET"])
def file_detail(request, file_id):
    if not operator_authorized(request):
        return JsonResponse({"error": "운영자 인증에 실패했습니다."}, status=401)
    item = _files_with_source_state().filter(pk=file_id).first()
    if not item:
        return JsonResponse({"error": "파일을 찾을 수 없습니다."}, status=404)
    versions = [
        {
            "id": v.id,
            "sha256": v.sha256,
            "created_at": v.created_at.isoformat(),
            "available": Path(v.stored_path).is_file(),
        }
        for v in _versions(item)
    ]
    events = [
        {
            "kind": event.kind,
            "created_at": event.created_at.isoformat(),
            "job_id": str(event.job_id),
            "sequence": event.job.sequence,
            "version_id": event.job.resolved_version_id,
        }
        for event in FileEvent.objects.filter(
            job__equipment_id=item.equipment_id, job__relative_path=item.relative_path
        ).select_related("job")
    ]
    events += [
        {
            "kind": "rollback",
            "created_at": event.created_at.isoformat(),
            "request_id": str(event.id),
            "version_id": event.version_id,
        }
        for event in RollbackEvent.objects.filter(equipment_file=item)
    ]
    events.sort(key=lambda e: e["created_at"])
    return JsonResponse(
        {"file": _file_payload(item), "versions": versions, "events": events}
    )


@require_http_methods(["GET"])
def version_content(request, file_id, version_id):
    if not operator_authorized(request):
        return JsonResponse({"error": "운영자 인증에 실패했습니다."}, status=401)
    item = EquipmentFile.objects.filter(pk=file_id).first()
    version = _versions(item).filter(pk=version_id).first() if item else None
    if not version:
        return JsonResponse({"error": "버전을 찾을 수 없습니다."}, status=404)
    try:
        return FileResponse(
            Path(version.stored_path).open("rb"),
            as_attachment=True,
            filename=PurePosixPath(item.relative_path).name,
        )
    except OSError:
        return JsonResponse({"error": "보존된 파일을 읽을 수 없습니다."}, status=404)


@csrf_exempt
@require_http_methods(["POST"])
def rollback(request, file_id):
    if not operator_authorized(request):
        return JsonResponse({"error": "운영자 인증에 실패했습니다."}, status=401)
    try:
        data = json.loads(request.body)
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("request_id"), str)
            or type(data.get("version_id")) is not int
        ):
            raise ValueError("롤백 요청 ID 또는 버전 형식이 올바르지 않습니다.")
        request_id = parse_uuid(data["request_id"])
        version_id = data["version_id"]
        if not 1 <= version_id <= MAX_DATABASE_ID:
            raise ValueError("버전 번호가 올바르지 않습니다.")
        expected = data.get("expected_active_version_id")
        if expected is not None and (type(expected) is not int or not 1 <= expected <= MAX_DATABASE_ID):
            raise ValueError("활성 버전 번호가 올바르지 않습니다.")
    except (KeyError, TypeError, ValueError):
        return JsonResponse({"error": "롤백 정보가 올바르지 않습니다."}, status=400)
    with transaction.atomic():
        item = EquipmentFile.objects.select_for_update().filter(pk=file_id).first()
        if not item:
            return JsonResponse({"error": "파일을 찾을 수 없습니다."}, status=404)
        existing = RollbackEvent.objects.filter(pk=request_id).first()
        if existing:
            if (existing.equipment_file_id, existing.version_id) != (
                item.id,
                version_id,
            ):
                return JsonResponse(
                    {"error": "같은 요청 ID의 롤백 정보가 다릅니다."}, status=409
                )
            return JsonResponse(
                {
                    "request_id": str(existing.id),
                    "version_id": existing.version_id,
                    "active_version_id": item.active_version_id,
                }
            )
        if "expected_active_version_id" in data and item.active_version_id != expected:
            return JsonResponse({"error": "활성 버전이 변경되었습니다.", "code": "active_version_changed"}, status=409)
        version = _versions(item).filter(pk=version_id).first()
        if not version:
            return JsonResponse(
                {"error": "해당 파일의 버전을 찾을 수 없습니다."}, status=404
            )
        try:
            digest = hashlib.sha256()
            with Path(version.stored_path).open("rb") as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != version.sha256:
                raise ValueError("파일 해시 불일치")
        except (OSError, ValueError):
            return JsonResponse(
                {"error": "보존된 버전을 확인할 수 없습니다."}, status=409
            )
        event, created = RollbackEvent.objects.get_or_create(
            id=request_id, defaults={"equipment_file": item, "version": version}
        )
        if not created:
            if (event.equipment_file_id, event.version_id) != (item.id, version.id):
                return JsonResponse(
                    {"error": "같은 요청 ID의 롤백 정보가 다릅니다."}, status=409
                )
            return JsonResponse(
                {
                    "request_id": str(event.id),
                    "version_id": event.version_id,
                    "active_version_id": item.active_version_id,
                }
            )
        item.active_version = version
        item.save(update_fields=["active_version"])
    return JsonResponse(
        {
            "request_id": str(event.id),
            "version_id": version.id,
            "active_version_id": version.id,
        },
        status=201,
    )


def agent_payload(request):
    data = json.loads(request.body)
    if not isinstance(data, dict):
        raise TypeError("JSON 객체가 필요합니다.")
    equipment = data["equipment"]
    relative = data["path"]
    path = PurePosixPath(relative)
    if (
        not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", equipment)
        or not relative
        or path.is_absolute()
        or ".." in path.parts
        or "\\" in relative
        or "\x00" in relative
    ):
        raise ValueError("작업 정보가 올바르지 않습니다.")
    return data


@csrf_exempt
@require_http_methods(["POST"])
def submit_deletion(request):
    if not authorized(request):
        return JsonResponse({"error": "Agent 인증에 실패했습니다."}, status=401)
    try:
        data = agent_payload(request)
        job_id = parse_uuid(data["id"])
        sequence = data["sequence"]
        kind = data.get("kind", "delete")
        if (
            type(sequence) is not int
            or not 1 <= sequence <= MAX_DATABASE_ID
            or kind not in ("delete", "create_missing")
        ):
            raise ValueError("순서 번호가 올바르지 않습니다.")
    except (KeyError, TypeError, ValueError):
        return JsonResponse({"error": "작업 정보가 올바르지 않습니다."}, status=400)
    if data["equipment"] != request.headers["X-Equipment-Id"]:
        return JsonResponse({"error": "다른 장비에 접근할 수 없습니다."}, status=403)
    with transaction.atomic():
        file_state, _ = EquipmentFile.objects.get_or_create(
            equipment_id=data["equipment"], relative_path=data["path"]
        )
        file_state = EquipmentFile.objects.select_for_update().get(pk=file_state.pk)
        job = Job.objects.filter(pk=job_id).first()
        if job:
            if (job.equipment_id, job.relative_path, job.sequence, job.kind) != (
                data["equipment"],
                data["path"],
                sequence,
                kind,
            ):
                transaction.set_rollback(True)
                return JsonResponse(
                    {"error": "기존 작업 정보와 일치하지 않습니다."}, status=409
                )
        else:
            if (
                sequence <= file_state.last_sequence
                or Job.objects.filter(
                    equipment_id=data["equipment"],
                    relative_path=data["path"],
                    sequence=sequence,
                ).exists()
            ):
                return JsonResponse(
                    {"error": "이미 사용된 파일 순서 번호입니다."}, status=409
                )
            job = Job.objects.create(
                id=job_id,
                equipment_id=data["equipment"],
                relative_path=data["path"],
                sequence=sequence,
                sha256="",
                kind=kind,
                state=Job.State.READY,
            )
    try:
        store_job.delay(str(job.id))
    except OperationalError:
        logger.warning(
            "삭제 작업을 큐에 등록하지 못했습니다: %s", job.id, exc_info=True
        )
    return job_response(job, 202)


@csrf_exempt
@require_http_methods(["POST"])
def submit_incident(request):
    if not authorized(request):
        return JsonResponse({"error": "Agent 인증에 실패했습니다."}, status=401)
    try:
        data = agent_payload(request)
        incident_id = parse_uuid(data["id"])
        kind = data["kind"]
        detail = data["detail"]
        job_id = parse_uuid(data["job_id"]) if data.get("job_id") is not None else None
        if (
            kind not in ("capture_failure", "snapshot_removed", "local_state_lost")
            or not isinstance(detail, str)
            or len(detail) > 4000
        ):
            raise ValueError("오류 정보가 올바르지 않습니다.")
    except (KeyError, TypeError, ValueError):
        return JsonResponse({"error": "오류 정보가 올바르지 않습니다."}, status=400)
    if data["equipment"] != request.headers["X-Equipment-Id"]:
        return JsonResponse({"error": "다른 장비에 접근할 수 없습니다."}, status=403)
    with transaction.atomic():
        existing = (
            AgentIncident.objects.select_for_update().filter(pk=incident_id).first()
        )
        if existing and (
            existing.equipment_id,
            existing.relative_path,
            existing.kind,
            existing.detail,
            existing.job_id,
        ) != (data["equipment"], data["path"], kind, detail, job_id):
            return JsonResponse(
                {"error": "기존 오류 정보와 일치하지 않습니다."}, status=409
            )
        job = (
            Job.objects.select_for_update().filter(pk=job_id).first()
            if job_id
            else None
        )
        if job and (job.equipment_id, job.relative_path) != (
            data["equipment"],
            data["path"],
        ):
            return JsonResponse({"error": "작업 정보와 일치하지 않습니다."}, status=409)
        lost = (
            kind == "snapshot_removed"
            and job_id is not None
            and not has_server_copy(job_id, job)
            and (job is None or job.state in (Job.State.FAILED, Job.State.LOST))
        )
        incident, created = AgentIncident.objects.get_or_create(
            id=incident_id,
            defaults={
                "equipment_id": data["equipment"],
                "relative_path": data["path"],
                "kind": kind,
                "detail": detail,
                "job_id": job_id,
                "confirmed_loss": lost,
            },
        )
        if lost and job and job.state == Job.State.FAILED:
            job.state = Job.State.LOST
            job.error = (
                "Agent와 서버에 복구 가능한 사본이 없어 수집 내용이 손실됐습니다."
            )
            job.save(update_fields=["state", "error"])
        if created and kind == "local_state_lost":
            failed_jobs = Job.objects.select_for_update().filter(
                equipment_id=data["equipment"],
                state=Job.State.FAILED,
                created_at__lte=incident.created_at,
            )
            for old_job in failed_jobs:
                if not has_server_copy(old_job.id, old_job):
                    old_job.state = Job.State.LOST
                    old_job.error = (
                        "Agent 로컬 기록과 서버 사본이 없어 수집 내용이 손실됐습니다."
                    )
                    old_job.save(update_fields=["state", "error"])
    return JsonResponse({"id": str(incident.id)}, status=201 if created else 200)


@require_http_methods(["GET"])
def equipment_recovery(request, equipment):
    """Agent 기록이 없을 때 서버의 파일별 마지막 할당 순서를 제공한다."""
    if not authorized(request):
        return JsonResponse({"error": "Agent 인증에 실패했습니다."}, status=401)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", equipment):
        return JsonResponse({"error": "장비 정보가 올바르지 않습니다."}, status=400)
    if equipment != request.headers["X-Equipment-Id"]:
        return JsonResponse({"error": "다른 장비에 접근할 수 없습니다."}, status=403)
    states = {
        row["relative_path"]: row["last_sequence"]
        for row in EquipmentFile.objects.filter(equipment_id=equipment).values(
            "relative_path", "last_sequence"
        )
    }
    for row in (
        Job.objects.filter(equipment_id=equipment)
        .values("relative_path")
        .annotate(max_sequence=Max("sequence"))
    ):
        states[row["relative_path"]] = max(
            states.get(row["relative_path"], 0), row["max_sequence"]
        )
    return JsonResponse({"equipment": equipment, "files": states})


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
    equipment = request.headers.get("X-Equipment-Id", "")
    key = request.headers.get("X-Agent-Key", "")
    expected = settings.AGENT_CREDENTIALS.get(equipment)
    return bool(expected and key) and hmac.compare_digest(
        hashlib.sha256(key.encode()).digest(), hashlib.sha256(expected.encode()).digest()
    )


def job_response(job, code=200):
    missing_sequence = None
    retransmit = False
    server_recovery = False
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
            if previous is None or previous.state in (Job.State.FAILED, Job.State.LOST):
                missing_sequence = next_sequence
    if job.state == Job.State.FAILED:
        file_state = EquipmentFile.objects.filter(
            equipment_id=job.equipment_id, relative_path=job.relative_path
        ).first()
        server_recovery = (
            job.sequence > (file_state.last_sequence if file_state else 0)
            and not (settings.DATA_ROOT / "incoming" / str(job.id)).is_file()
            and has_server_copy(job.id, job)
        )
        retransmit = job.sequence > (
            file_state.last_sequence if file_state else 0
        ) and not has_server_copy(job.id, job)
    return JsonResponse(
        {
            "id": str(job.id),
            "state": job.state,
            "error": job.error,
            "version_id": job.resolved_version_id,
            "missing_sequence": missing_sequence,
            "retransmit": retransmit,
            "server_recovery": server_recovery,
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
        event_kind = request.headers.get("X-Event-Kind", "auto")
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
            or event_kind not in ("auto", "created", "modified")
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
                "event_kind": event_kind,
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
        if not created and (
            job.equipment_id, job.relative_path, job.sequence, job.sha256, job.event_kind
        ) != (equipment, relative, sequence, expected, event_kind):
            transaction.set_rollback(True)
            return JsonResponse(
                {"error": "같은 작업 ID의 기존 정보와 일치하지 않습니다."}, status=409
            )
        retry_receiving = (
            not created
            and job.state == Job.State.FAILED
            and not (settings.DATA_ROOT / "incoming" / str(job.id)).exists()
            and sequence > file_state.last_sequence
            and (
                job.equipment_id,
                job.relative_path,
                job.sequence,
                job.sha256,
                job.event_kind,
            )
            == (equipment, relative, sequence, expected, event_kind)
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
        if (
            job.equipment_id,
            job.relative_path,
            job.sequence,
            job.sha256,
            job.event_kind,
        ) != (
            equipment,
            relative,
            sequence,
            expected,
            event_kind,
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
        return job_response(Job.objects.get(pk=job_id, equipment_id=request.headers["X-Equipment-Id"]))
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
        successor = Job.objects.get(pk=job_id, equipment_id=request.headers["X-Equipment-Id"])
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
            previous.state not in (Job.State.FAILED, Job.State.LOST)
            or has_server_copy(previous.id, previous)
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
