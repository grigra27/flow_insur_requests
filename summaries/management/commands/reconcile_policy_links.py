from django.core.management.base import BaseCommand

from summaries.models import PolicyLinkReservation
from summaries.services.policy_reservation import reconcile


class Command(BaseCommand):
    help = 'Сверяет незавершённые операции привязки с реестром Полисы.'

    def handle(self, *args, **options):
        done = unresolved = 0
        for reservation in PolicyLinkReservation.objects.filter(state='pending').iterator():
            if reconcile(reservation):
                done += 1
            else:
                unresolved += 1
        self.stdout.write(f'Подтверждено результатов: {done}. Ожидают сверки: {unresolved}.')
