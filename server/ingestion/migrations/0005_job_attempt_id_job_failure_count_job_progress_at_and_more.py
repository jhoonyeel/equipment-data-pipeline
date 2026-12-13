from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [  # noqa: RUF012 - Django 마이그레이션 선언
        ("ingestion", "0004_equipmentfile_active_version_and_more"),
    ]

    operations = [  # noqa: RUF012 - Django 마이그레이션 선언
        migrations.AddField(
            model_name="job",
            name="attempt_id",
            field=models.UUIDField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="job",
            name="failure_count",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="job",
            name="progress_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="job",
            name="progress_bytes",
            field=models.PositiveBigIntegerField(default=0),
        ),
    ]
