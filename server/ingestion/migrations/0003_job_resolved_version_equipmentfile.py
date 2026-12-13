# Django 5.2.20으로 생성한 마이그레이션

import django.db.models.deletion
from django.db import migrations, models


def link_existing_versions(apps, schema_editor):
    """기존에 저장된 작업이 자신이 생성한 버전을 계속 가리키게 한다."""
    job_model = apps.get_model("ingestion", "Job")
    version_model = apps.get_model("ingestion", "FileVersion")
    database = schema_editor.connection.alias
    for version_id, job_id in (
        version_model.objects.using(database).values_list("id", "job_id").iterator()
    ):
        job_model.objects.using(database).filter(pk=job_id).update(
            resolved_version_id=version_id
        )


class Migration(migrations.Migration):
    dependencies = [  # noqa: RUF012 - Django 마이그레이션 선언
        ("ingestion", "0002_job_retrying"),
    ]

    operations = [  # noqa: RUF012 - Django 마이그레이션 선언
        migrations.AddField(
            model_name="job",
            name="resolved_version",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="collection_jobs",
                to="ingestion.fileversion",
            ),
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
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("equipment_id", "relative_path"),
                        name="unique_equipment_file",
                    )
                ],
            },
        ),
        migrations.RunPython(link_existing_versions, migrations.RunPython.noop),
    ]
