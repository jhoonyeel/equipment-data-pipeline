from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("ingestion", "0001_initial")]  # noqa: RUF012 - Django 마이그레이션 선언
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
                ],
                default="receiving",
                max_length=16,
            ),
        ),
    ]
