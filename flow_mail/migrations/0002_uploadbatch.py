from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('flow_mail', '0001_initial')]
    operations = [
        migrations.CreateModel(
            name='UploadBatch',
            fields=[
                ('id', models.UUIDField(primary_key=True, serialize=False)),
                ('actor_id', models.PositiveBigIntegerField()),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('claimed', models.BooleanField(default=False)),
                ('receipts', models.JSONField(default=dict)),
            ],
        ),
    ]
