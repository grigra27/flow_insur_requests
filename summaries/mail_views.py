"""Журнал сотрудников читает сохранённую историю без обращения к почтовому сервису."""
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from insurance_requests.decorators import admin_required, user_required

from .services import analytics_mail


@never_cache
@user_required
@require_GET
def journal(request):
    if not request.user.is_active:
        raise PermissionDenied
    context = analytics_mail.journal(request.user, request.GET)
    return render(request, 'summaries/analytics_mail.html', context)


@never_cache
@user_required
@require_GET
def detail(request, pk):
    if not request.user.is_active:
        raise PermissionDenied
    context = analytics_mail.detail(request.user, pk)
    return render(request, 'summaries/analytics_mail_detail.html', context)


@never_cache
@user_required
@require_GET
def inbox(request):
    if not request.user.is_active:
        raise PermissionDenied
    return render(request, 'summaries/mail_inbox.html')


# Старые закладки сохраняют ограничения раздела аналитики.
legacy_journal = admin_required(journal)
legacy_detail = admin_required(detail)
