import django.db.models.deletion
from django.db import migrations, models


def initialize_file_state(apps, schema_editor):
    """기존 완료 작업의 순서를 확인한 뒤 마지막 버전을 활성화한다."""
    job_model = apps.get_model("ingestion", "Job")
    file_model = apps.get_model("ingestion", "EquipmentFile")
    database = schema_editor.connection.alias
    jobs = (
        job_model.objects.using(database)
        .filter(state="complete")
        .order_by("equipment_id", "relative_path", "sequence", "created_at")
    )
    previous = {}
    for job in jobs.iterator():
        key = (job.equipment_id, job.relative_path)
        expected = previous.get(key, 0) + 1
        if job.sequence != expected or job.resolved_version_id is None:
            raise RuntimeError(
                f"기존 완료 작업의 순서를 복원할 수 없습니다: {key}, "
                f"기대 번호 {expected}, 실제 번호 {job.sequence}"
            )
        file_model.objects.using(database).update_or_create(
            equipment_id=job.equipment_id,
            relative_path=job.relative_path,
            defaults={
                "last_sequence": job.sequence,
                "active_version_id": job.resolved_version_id,
            },
        )
        previous[key] = job.sequence


class Migration(migrations.Migration):
    dependencies = [  # noqa: RUF012 - Django 마이그레이션 선언
        ("ingestion", "0003_job_resolved_version_equipmentfile"),
    ]

    operations = [  # noqa: RUF012 - Django 마이그레이션 선언
        migrations.AddField(
            model_name="equipmentfile",
            name="active_version",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="ingestion.fileversion",
            ),
        ),
        migrations.AddField(
            model_name="equipmentfile",
            name="last_sequence",
            field=models.PositiveBigIntegerField(default=0),
        ),
        migrations.RunPython(initialize_file_state, migrations.RunPython.noop),
    ]
