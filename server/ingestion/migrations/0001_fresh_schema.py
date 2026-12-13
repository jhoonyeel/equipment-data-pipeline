import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [  # noqa: RUF012 - Django 마이그레이션 선언
    ]

    operations = [  # noqa: RUF012 - Django 마이그레이션 선언
        migrations.CreateModel(
            name="FileVersion",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("stored_path", models.TextField()),
                ("sha256", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.CreateModel(
            name="EquipmentFile",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("equipment_id", models.CharField(max_length=100)),
                ("relative_path", models.TextField()),
                ("last_sequence", models.PositiveBigIntegerField(default=0)),
                (
                    "active_version",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="ingestion.fileversion",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="Job",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("equipment_id", models.CharField(max_length=100)),
                ("relative_path", models.TextField()),
                ("sequence", models.PositiveBigIntegerField()),
                ("sha256", models.CharField(max_length=64)),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("receiving", "Receiving"),
                            ("ready", "Ready"),
                            ("processing", "Processing"),
                            ("retrying", "Retrying"),
                            ("complete", "Complete"),
                            ("failed", "Failed"),
                            ("skipped", "Skipped"),
                        ],
                        default="receiving",
                        max_length=16,
                    ),
                ),
                ("error", models.TextField(blank=True)),
                ("attempt_id", models.UUIDField(blank=True, null=True)),
                ("progress_bytes", models.PositiveBigIntegerField(default=0)),
                ("progress_at", models.DateTimeField(blank=True, null=True)),
                ("failure_count", models.PositiveIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "resolved_version",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="collection_jobs",
                        to="ingestion.fileversion",
                    ),
                ),
            ],
        ),
        migrations.AddField(
            model_name="fileversion",
            name="job",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="version",
                to="ingestion.job",
            ),
        ),
        migrations.CreateModel(
            name="FileEvent",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("kind", models.CharField(default="created", max_length=16)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "job",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="event",
                        to="ingestion.job",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="SkippedSequence",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("sequence", models.PositiveBigIntegerField()),
                ("reason", models.TextField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "equipment_file",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="ingestion.equipmentfile",
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="equipmentfile",
            constraint=models.UniqueConstraint(
                fields=("equipment_id", "relative_path"), name="unique_equipment_file"
            ),
        ),
        migrations.AddConstraint(
            model_name="job",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("state", "processing"), _negated=True),
                    models.Q(
                        ("attempt_id__isnull", False), ("progress_at__isnull", False)
                    ),
                    _connector="OR",
                ),
                name="processing_requires_attempt_and_progress",
            ),
        ),
        migrations.AddConstraint(
            model_name="skippedsequence",
            constraint=models.UniqueConstraint(
                fields=("equipment_file", "sequence"), name="unique_skipped_sequence"
            ),
        ),
    ]
