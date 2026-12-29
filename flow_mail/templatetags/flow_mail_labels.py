"""Russian labels shared by the outgoing mail screens."""
from django import template

register = template.Library()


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
def mail_status(value):
    return {
        "accepted": "принята сервером",
        "rejected": "отклонена сервером",
        "not_sent": "не передана",
        "unknown": "нужна сверка",
        "excluded": "не дублируется при повторе",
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
        "no_primary_recipient": "Сервер отклонил все основные адреса. Письмо не передано.",
        "recipient_refused": "Часть основных адресов отклонена. Проверьте список перед повтором.",
        "copy_refused": "Сервер не принял копию. Повторять отправку основным адресатам не нужно.",
        "data_refused": "Почтовый сервер отклонил письмо.",
        "no_final_response": "Почтовый сервер не подтвердил результат. Нужна сверка.",
        "sending_disabled": "Отправка приостановлена.",
        "start_expired": "Истекло время ожидания в очереди. Проверьте комплект заново.",
        "preview_expired": "Истёк срок подтверждения. Подготовьте новый просмотр.",
        "reminder_not_allowed": "Напоминание остановлено. Проверьте актуальный статус в своде.",
        "profile_changed": "Изменились параметры отправки. Требуется повторная проверка.",
        "rule_unavailable": "Правило адресации недоступно. Обратитесь к редактору адресной книги.",
        "route_changed": "Изменились адреса. Проверьте получателей заново.",
        "operation_in_progress": "По этой компании уже есть незавершённая отправка.",
        "already_requested": "Запрос уже принят. Для нового письма укажите причину повтора.",
        "smtp_unavailable": "Нет связи с почтовым сервером. Передача письма не началась.",
        "mail_unavailable": "Связь с почтовым модулем прервалась. Сверьте результат.",
        "reconciled": "Результат подтверждён оператором при сверке.",
    }.get(code, "Проверьте состояние отправки в истории или обратитесь к оператору.")
