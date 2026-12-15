"""Backfill the old «Изъятое» suffix without changing request identity."""
import json
import re
from collections import Counter

from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError

MARKER = re.compile('изъят', re.IGNORECASE)
EXACT_SUFFIX = re.compile(r'\s+изъятое$', re.IGNORECASE)


def historical_plan(requests):
    """Read-only plan, shared with the operational audit command."""
    rows = requests.filter(dfa_number__iregex='изъят').order_by('pk').values_list(
        'pk', 'dfa_number', 'is_pledged_property',
    )
    for pk, old, pledged in rows.iterator():
        if pledged:
            yield pk, old, old, 'conflicts'
            continue
        number = old.strip()
        base = EXACT_SUFFIX.sub('', number) if EXACT_SUFFIX.search(number) else ''
        if base and re.search(r'[0-9]', base) and not MARKER.search(base):
            yield pk, old, base, 'normalized'
        elif number.casefold() in ('изъятое', 'номер дфа не указан изъятое'):
            yield pk, old, old, 'empty_original'
        else:
            yield pk, old, old, 'ambiguous'


def backfill(apps, schema_editor):
    requests = apps.get_model('insurance_requests', 'InsuranceRequest').objects.using(schema_editor.connection.alias)
    plan = list(historical_plan(requests))
    counts = Counter(kind for _, _, _, kind in plan)
    for pk, old, new, kind in plan:
        if kind == 'conflicts':
            continue
        values = {'is_seized_property': True}
        if kind == 'normalized':
            values['dfa_number'] = new
        if requests.filter(pk=pk, dfa_number=old, is_pledged_property=False).update(**values) != 1:
            raise RuntimeError('A request changed during the seized property migration')
    print('Seized property backfill', json.dumps({
        'historical': len(plan),
        'migrated': len(plan) - counts['conflicts'],
        **{name: counts[name] for name in ('normalized', 'empty_original', 'ambiguous', 'conflicts')},
    }))


def reverse_empty_backfill(apps, schema_editor):
    requests = apps.get_model('insurance_requests', 'InsuranceRequest').objects.using(schema_editor.connection.alias)
    if requests.filter(is_seized_property=True).exists():
        raise IrreversibleError('Восстановите номера ДФА и признаки из предрелизной копии по инструкции.')


class Migration(migrations.Migration):
    dependencies = [('insurance_requests', '0052_pledged_property')]
    operations = [
        migrations.AddField(
            model_name='insurancerequest', name='is_seized_property',
            field=models.BooleanField(default=False, db_default=False, verbose_name='Изъятое имущество'),
        ),
        migrations.AddConstraint(
            model_name='insurancerequest',
            constraint=models.CheckConstraint(
                condition=~(models.Q(is_seized_property=True) & models.Q(is_pledged_property=True)),
                name='request_exclusive_property_kind',
                violation_error_message='Выберите только один вид имущества: изъятое или залоговое.',
            ),
        ),
        migrations.RunPython(backfill, reverse_empty_backfill),
    ]
