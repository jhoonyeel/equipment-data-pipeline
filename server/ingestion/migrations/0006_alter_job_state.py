from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [  # noqa: RUF012 - Django 마이그레이션 선언
        ("ingestion", "0005_job_attempt_id_job_failure_count_job_progress_at_and_more"),
    ]

    operations = [  # noqa: RUF012 - Django 마이그레이션 선언
        migrations.AlterField(
            model_name="job",
            name="state",
            field=models.CharField(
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
    ]
