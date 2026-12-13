from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [  # noqa: RUF012 - Django 마이그레이션 선언
        ("ingestion", "0007_skippedsequence"),
    ]

    operations = [  # noqa: RUF012 - Django 마이그레이션 선언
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
    ]
