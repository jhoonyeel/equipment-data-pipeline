import uuid

from django.db import models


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


class FileVersion(models.Model):
    job = models.OneToOneField(Job, on_delete=models.PROTECT, related_name="version")
    stored_path = models.TextField()
    sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)


class FileEvent(models.Model):
    job = models.OneToOneField(Job, on_delete=models.PROTECT, related_name="event")
    kind = models.CharField(max_length=16, default="created")
    created_at = models.DateTimeField(auto_now_add=True)
