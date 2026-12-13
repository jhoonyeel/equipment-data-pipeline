from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("ingestion", "0004_job_event_kind_rollbackevent")]
    operations = [migrations.CreateModel(name="AgentStatus", fields=[
        ("equipment_id", models.CharField(max_length=100, primary_key=True, serialize=False)),
        ("last_seen", models.DateTimeField()),
        ("activity", models.CharField(max_length=32)),
        ("initial_failures", models.PositiveIntegerField(default=0)),
    ])]
