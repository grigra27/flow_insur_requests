import time

from django.core.management.base import BaseCommand

from flow_mail.dispatch import reconcile
from flow_mail.staging import purge_expired


class Command(BaseCommand):
    help = 'Проверяет ранее подтверждённые операции ЗС. Писем не отправляет.'

    def add_arguments(self, parser):
        parser.add_argument('--watch', action='store_true', help='Повторять сверку каждые 45 секунд')

    def handle(self, *args, **options):
        while True:
            started = time.monotonic()
            purge_expired()
            counts = reconcile()
            output = self.stderr if any(counts.values()) else self.stdout
            output.write(' '.join(f'{k}={v}' for k, v in counts.items()))
            if not options['watch']:
                break
            time.sleep(max(1, 45 - (time.monotonic() - started)))
