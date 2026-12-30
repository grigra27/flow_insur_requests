"""Russian labels shared by the outgoing mail screens."""
import re

from django import template

register = template.Library()


@register.filter
def contact_name(address, names):
    return names.get(address.strip().casefold(), '') if names and address else ''


@register.filter
def contact_labels(raw, names):
    addresses = [s.strip() for s in re.split('[,;]', raw) if s.strip()]
    labels = []
    for address in addresses:
        name = contact_name(address, names)
        if name:
            labels.append(f'{name} · {address}' if len(addresses) > 1 else name)
    return '\n'.join(labels)


@register.filter
def named_addresses(addresses, names):
    """Plain text only. Django escapes the labels in the template."""
    if isinstance(addresses, str):
        addresses = [s.strip() for s in re.split('[,;]', addresses) if s.strip()]
    result = []
    for address in addresses:
        name = contact_name(address, names)
        result.append(f'{name} <{address}>' if name else address)
    return ', '.join(result)


@register.filter
def mail_count(number):
    n = int(number)
    if 11 <= n % 100 <= 14:
        word = "писем"
    elif n % 10 == 1:
        word = "письмо"
    elif 2 <= n % 10 <= 4:
        word = "письма"
    else:
        word = "писем"
    return f"{n} {word}"


@register.filter
def mail_recipient(value):
    return {
        "accepted": "Отправлено",
        "rejected": "Отклонено",
        "not_sent": "Не отправлено",
    }.get(value, "Нужна проверка")


@register.filter
def mail_copy(value):
    return {
        "accepted": "отправлена",
        "rejected": "отклонена",
        "not_sent": "не отправлена",
        "excluded": "не предусмотрена",
    }.get(value, "нужна проверка")


@register.filter
def mail_reason(value):
    return {
        "rejected": "ошибка при предыдущей отправке",
        "requested_by_insurer": "по просьбе страховой компании",
        "address_correction": "исправление адресата",
        "not_received": "письмо не получили",
        "other": "другое",
        "overdue": "срок ответа истёк",
        "terms_changed": "изменены условия",
    }.get(value, "требуется проверка")


@register.filter
def mail_issue(code):
    return {
        "no_primary_recipient": "Все адреса в поле «Кому» отклонены. Проверьте написание адресов.",
        "recipient_refused": "Часть адресов отклонена. Проверьте их перед повтором.",
        "copy_refused": "Письмо отправлено основным получателям. Не все копии удалось отправить.",
        "data_refused": "Почта отклонила письмо. Проверьте текст и вложения.",
        "sender_refused": "Почта отклонила адрес отправителя. Обратитесь к администратору.",
        "no_final_response": "Нет подтверждения отправки. До проверки не отправляйте письмо повторно.",
        "sending_disabled": "Отправка приостановлена.",
        "owner_only": "У вас нет доступа к отправке.",
        "start_expired": "Отправка не началась вовремя. Подготовьте письмо заново.",
        "preview_expired": "Время на проверку истекло. Подготовьте письмо заново.",
        "reminder_not_allowed": "Напоминание отменено. Проверьте статус компании в своде.",
        "profile_changed": "Настройки почты изменились. Подготовьте письмо заново.",
        "rule_unavailable": "Не удалось подобрать адреса. Проверьте адресную книгу.",
        "route_changed": "Адреса изменились. Проверьте получателей ещё раз.",
        "operation_in_progress": "Предыдущее письмо этой компании ещё отправляется.",
        "already_requested": "Запрос уже отправлен. Для повтора укажите причину.",
        "smtp_unavailable": "Не удалось подключиться к почте. Попробуйте позже.",
        "check_unavailable": "Не удалось обновить статус. До проверки не отправляйте письмо повторно.",
        "mail_unavailable": "Связь с почтой прервалась. До проверки не отправляйте письмо повторно.",
        "reconciled": "Результат проверен вручную.",
    }.get(code, "Проверьте статус письма в истории или обратитесь к администратору.")
