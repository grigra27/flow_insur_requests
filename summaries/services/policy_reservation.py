"""Согласование записи связи с изменением вида исходной заявки."""
import requests
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction

from insurance_requests.models import InsuranceRequest
from summaries.models import InsuranceSummary, PolicyLinkReservation
from .policy_handoff import (
    InactiveAcceptance, _registry_status, polis_base_url, snapshot_and_options,
)


def lock_request_and_summary(summary_id):
    request_id = InsuranceSummary.objects.values_list('request_id', flat=True).get(pk=summary_id)
    source = InsuranceRequest.objects.select_for_update().get(pk=request_id)
    summary = InsuranceSummary.objects.select_for_update().get(pk=summary_id, request_id=request_id)
    summary.request = source
    return summary


@transaction.atomic
def reserve(summary_id, operation, revision, kind, version):
    summary = lock_request_and_summary(summary_id)
    snapshot, _ = snapshot_and_options(summary, contract=2)
    expected = (snapshot['revision'], snapshot['property_kind'], snapshot['property_kind_version'])
    if (revision, kind, version) != expected:
        raise InactiveAcceptance('Вид имущества или условия акцепта изменились.')
    reservation, _ = PolicyLinkReservation.objects.get_or_create(
        pk=operation,
        defaults={'summary': summary, 'revision': revision, 'property_kind': kind, 'property_kind_version': version},
    )
    if (reservation.summary_id != summary_id or reservation.state != PolicyLinkReservation.State.PENDING
            or (reservation.revision, reservation.property_kind, reservation.property_kind_version) != expected):
        raise InactiveAcceptance('Операция больше недоступна.')
    return reservation


def finish(operation, state):
    changed = PolicyLinkReservation.objects.filter(pk=operation, state='pending').update(state=state)
    return bool(changed or PolicyLinkReservation.objects.filter(pk=operation, state=state).exists())


def reconcile(reservation):
    # Выполняется без блокировки строки заявки. Реестр ждёт локального решения
    # транзакции записи либо фиксирует окончательный отказ для данного UUID.
    try:
        response = requests.post(
            f'{polis_base_url()}/internal/flow/v1/link-operations/{reservation.pk}/settle/',
            headers={'Authorization': f'Bearer {settings.FLOW_SERVICE_TOKEN}'},
            timeout=(1.5, 3), allow_redirects=False,
        )
        if not response.ok:
            return False
        state = response.json()['state']
        return state in ('committed', 'aborted') and finish(reservation.pk, state)
    except (ValueError, KeyError, TypeError, requests.RequestException):
        return False


def check_kind_change(previous):
    """Вызывается с заблокированной строкой заявки, как и reserve()."""
    summary = InsuranceSummary.objects.filter(request_id=previous.pk).values('pk').first()
    if not summary:
        return
    if PolicyLinkReservation.objects.filter(summary_id=summary['pk'], state='pending').exists():
        raise ValidationError('В «Полисах» ещё уточняется результат привязки. Повторите сохранение позже.')
    if not (settings.FLOW_SERVICE_TOKEN or settings.FLOW_HANDOFF_ENABLED):
        return
    try:
        status = _registry_status(polis_base_url(), summary['pk'])
        links = status['links']
        if not isinstance(links, list):
            raise ValueError
    except (ValueError, KeyError, TypeError, requests.RequestException):
        raise ValidationError('Не удалось проверить связи с «Полисами». Повторите сохранение позже.') from None
    if links:
        raise ValidationError('Свод связан с полисом. Чтобы изменить вид имущества, сначала удалите связь в «Полисах».')
    # Старый реестр способен сохранить ранее прочитанный акцепт без резерва.
    if status.get('property_kind_contract') != 2:
        raise ValidationError('Дождитесь обновления реестра «Полисы», чтобы изменить вид акцептованной заявки.')
