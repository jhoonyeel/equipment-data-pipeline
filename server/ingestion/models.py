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

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    equipment_id = models.CharField(max_length=100)
    relative_path = models.TextField()
    sequence = models.PositiveBigIntegerField()
    sha256 = models.CharField(max_length=64)
    state = models.CharField(
        max_length=16, choices=State.choices, default=State.RECEIVING
    )
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_version = models.ForeignKey(
        "FileVersion",
        on_delete=models.PROTECT,
        related_name="collection_jobs",
        null=True,
        blank=True,
    )


class FileVersion(models.Model):
    job = models.OneToOneField(Job, on_delete=models.PROTECT, related_name="version")
    stored_path = models.TextField()
    sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)


class FileEvent(models.Model):
    job = models.OneToOneField(Job, on_delete=models.PROTECT, related_name="event")
    kind = models.CharField(max_length=16, default="created")
    created_at = models.DateTimeField(auto_now_add=True)
