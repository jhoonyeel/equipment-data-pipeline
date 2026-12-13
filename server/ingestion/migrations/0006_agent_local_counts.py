from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('ingestion', '0005_agentstatus')]
    operations = [
        migrations.AddField(model_name='agentstatus', name='local_pending', field=models.PositiveIntegerField(blank=True, null=True)),
        migrations.AddField(model_name='agentstatus', name='local_retrying', field=models.PositiveIntegerField(blank=True, null=True)),
        migrations.AddField(model_name='agentstatus', name='local_failures', field=models.PositiveIntegerField(blank=True, null=True)),
    ]
