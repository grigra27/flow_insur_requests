"""Presentation shared by the request history and the mail journal."""
from django.contrib.auth.models import User
from django.utils import timezone


def actor_names(ids):
    users = User.objects.only('username', 'first_name', 'last_name').in_bulk(ids)
    return {pk: (users[pk].get_full_name().strip() or users[pk].username)
            if pk in users else f'Сотрудник № {pk}' for pk in ids}


def describe_history(letters, marks, decisions):
    ids = {letter.dispatch.actor_id for letter in letters}
    ids.update(item.actor_id for item in [*marks, *decisions] if item.actor_id)
    names = actor_names(ids)
    now = timezone.now()
    for letter in letters:
        group = letter.dispatch
        letter.actor_name = names[group.actor_id]
        expired = (letter.state == 'draft' and not group.confirmed_at
                   and group.expires_at and group.expires_at <= now)
        letter.history_state = 'expired' if expired else letter.state
        letter.history_label = 'Срок истёк' if expired else letter.get_state_display()
    for item in [*marks, *decisions]:
        item.actor_name = names.get(item.actor_id)
    for decision in decisions:
        decision.description = {
            'accepted': 'Новые условия отправлены',
            'superseded': 'Условия изменились ещё раз',
        }.get(decision.reason, dict(decision.REASONS).get(decision.reason, 'Решение принято'))
