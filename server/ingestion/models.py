import uuid

from django.db import models


class EquipmentFile(models.Model):
    """장비와 상대 경로로 구분되는 파일의 동시 처리 기준이다."""

    equipment_id = models.CharField(max_length=100)
    relative_path = models.TextField()
    last_sequence = models.PositiveBigIntegerField(default=0)
    active_version = models.ForeignKey(
        "FileVersion", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        constraints = [  # noqa: RUF012 - Django 모델 제약 선언
            models.UniqueConstraint(
                fields=["equipment_id", "relative_path"], name="unique_equipment_file"
            )
        ]


class Job(models.Model):
    class State(models.TextChoices):
        RECEIVING = "receiving"
        READY = "ready"
        PROCESSING = "processing"
        RETRYING = "retrying"
        COMPLETE = "complete"
        FAILED = "failed"
        LOST = "lost"
        SKIPPED = "skipped"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    equipment_id = models.CharField(max_length=100)
    relative_path = models.TextField()
    sequence = models.PositiveBigIntegerField()
    sha256 = models.CharField(max_length=64)
    kind = models.CharField(max_length=16, default="content")
    event_kind = models.CharField(max_length=16, default="auto")
    state = models.CharField(
        max_length=16, choices=State.choices, default=State.RECEIVING
    )
    error = models.TextField(blank=True)
    attempt_id = models.UUIDField(null=True, blank=True)
    receive_attempt_id = models.UUIDField(null=True, blank=True)
    receive_progress_at = models.DateTimeField(null=True, blank=True)
    progress_bytes = models.PositiveBigIntegerField(default=0)
    progress_at = models.DateTimeField(null=True, blank=True)
    failure_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_version = models.ForeignKey(
        "FileVersion",
        on_delete=models.PROTECT,
        related_name="collection_jobs",
        null=True,
        blank=True,
    )

    class Meta:
        constraints = [  # noqa: RUF012 - Django 모델 제약 선언
            models.CheckConstraint(
                condition=~models.Q(state="processing")
                | models.Q(attempt_id__isnull=False, progress_at__isnull=False),
                name="processing_requires_attempt_and_progress",
            )
        ]


class FileVersion(models.Model):
    job = models.OneToOneField(Job, on_delete=models.PROTECT, related_name="version")
    stored_path = models.TextField()
    sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)


class FileEvent(models.Model):
    job = models.OneToOneField(Job, on_delete=models.PROTECT, related_name="event")
    kind = models.CharField(max_length=16, default="created")
    created_at = models.DateTimeField(auto_now_add=True)


class SkippedSequence(models.Model):
    """서버가 받지 못한 순서를 건너뛴 근거를 보존한다."""

    equipment_file = models.ForeignKey(EquipmentFile, on_delete=models.PROTECT)
    sequence = models.PositiveBigIntegerField()
    reason = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [  # noqa: RUF012 - Django 모델 제약 선언
            models.UniqueConstraint(
                fields=["equipment_file", "sequence"], name="unique_skipped_sequence"
            )
        ]


class AgentIncident(models.Model):
    id = models.UUIDField(primary_key=True, editable=False)
    equipment_id = models.CharField(max_length=100)
    relative_path = models.TextField()
    kind = models.CharField(max_length=32)
    detail = models.TextField()
    job_id = models.UUIDField(null=True, blank=True)
    confirmed_loss = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)


class RollbackEvent(models.Model):
    id = models.UUIDField(primary_key=True, editable=False)
    equipment_file = models.ForeignKey(EquipmentFile, on_delete=models.PROTECT)
    version = models.ForeignKey(FileVersion, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)


class AgentStatus(models.Model):
    equipment_id = models.CharField(max_length=100, primary_key=True)
    last_seen = models.DateTimeField()
    activity = models.CharField(max_length=32)
    initial_failures = models.PositiveIntegerField(default=0)
    local_pending = models.PositiveIntegerField(null=True, blank=True)
    local_retrying = models.PositiveIntegerField(null=True, blank=True)
    local_failures = models.PositiveIntegerField(null=True, blank=True)
