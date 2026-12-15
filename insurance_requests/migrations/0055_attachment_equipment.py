from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('insurance_requests', '0054_insurancerequest_property_kind_version')]

    operations = [
        migrations.AddField(
            model_name='insurancerequest',
            name='is_attachment_equipment',
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text='Используется, если имущество необходимо страховать по правилам страхования навесного оборудования спецтехники.',
                verbose_name='Навесное оборудование спецтехники',
            ),
        ),
        migrations.AddConstraint(
            model_name='insurancerequest',
            constraint=models.CheckConstraint(
                condition=models.Q(is_attachment_equipment=False) | models.Q(insurance_type='страхование имущества'),
                name='request_attachment_equipment_requires_property',
                violation_error_message='Навесное оборудование выбирается для вида «страхование имущества».',
            ),
        ),
    ]
