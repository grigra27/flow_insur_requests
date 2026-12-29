"""Административный журнал читает только сохранённую историю, без вызовов почтового сервиса."""
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from insurance_requests.decorators import can_view_mail_analytics, user_required

from .services import analytics_mail


@never_cache
@user_required
@require_GET
def journal(request):
    if not can_view_mail_analytics(request.user):
        raise PermissionDenied
    return render(request, 'summaries/analytics_mail.html', analytics_mail.journal(request.user, request.GET))


@never_cache
@user_required
@require_GET
def detail(request, pk):
    if not can_view_mail_analytics(request.user):
        raise PermissionDenied
    return render(request, 'summaries/analytics_mail_detail.html', analytics_mail.detail(request.user, pk))
