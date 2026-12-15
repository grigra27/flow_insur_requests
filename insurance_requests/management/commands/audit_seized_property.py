"""Preview the historical backfill without writing to the database."""
import hashlib
import json
from collections import Counter
from importlib import import_module

from django.core.management.base import BaseCommand

from insurance_requests.models import InsuranceRequest
from summaries.models import InsuranceSummary

migration = import_module('insurance_requests.migrations.0053_seized_property')


class Command(BaseCommand):
    help = 'Проверить перенос исторической отметки «Изъятое» без изменения данных.'

    def add_arguments(self, parser):
        parser.add_argument('--details', action='store_true', help='Включить ID заявок без номеров ДФА.')
        parser.add_argument('--after', action='store_true', help='Проверить заявки после миграции.')

    def handle(self, *args, **options):
        requests = InsuranceRequest.objects.all()
        plan = list(migration.historical_plan(requests))
        counts = Counter(kind for _, _, _, kind in plan)
        ids = [pk for pk, *_ in plan]
        normalized_bases = {new.casefold() for _, _, new, kind in plan if kind == 'normalized'}
        if options['after']:
            ids = list(requests.filter(is_seized_property=True).order_by('pk').values_list('pk', flat=True))
        summaries = list(InsuranceSummary.objects.filter(request_id__in=ids).order_by('pk').values_list('pk', 'request_id'))
        result = {
            'historical_markers_remaining' if options['after'] else 'historical': len(plan),
            'seized_flagged' if options['after'] else 'will_flag':
                len(ids) if options['after'] else len(ids) - counts['conflicts'],
            **{name: counts[name] for name in ('normalized', 'empty_original', 'ambiguous', 'conflicts')},
            'existing_same_number': sum(
                number.casefold() in normalized_bases
                for number in requests.exclude(pk__in=ids).values_list('dfa_number', flat=True).iterator()
            ) if normalized_bases else 0,
            'summaries': len(summaries),
            'summary_request_sha256': hashlib.sha256(json.dumps(summaries).encode()).hexdigest(),
        }
        if options['details']:
            result['request_ids'] = ids
            result['exceptions'] = {pk: kind for pk, _, _, kind in plan if kind != 'normalized'}
        self.stdout.write(json.dumps(result, ensure_ascii=False))
