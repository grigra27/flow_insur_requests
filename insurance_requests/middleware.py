import re

from django.shortcuts import redirect
from django.urls import reverse
from django.conf import settings
from django.http import HttpResponseRedirect
from django.contrib.auth.views import redirect_to_login
from django.utils.cache import add_never_cache_headers


class AuthenticationMiddleware:
    """
    Middleware для проверки аутентификации пользователей.
    Перенаправляет неавторизованных пользователей на страницу входа.
    """
    
    def __init__(self, get_response):
        self.get_response = get_response
        
        # Список URL, не требующих аутентификации
        self.public_urls = [
            '/admin/login/',
            '/admin/logout/',
            '/login/',
            '/logout/',
            '/static/',
            '/healthz/',
            '/landing/',
        ]
    
    def __call__(self, request):
        # Проверяем, требует ли URL аутентификации
        if not self._is_public_url(request.path) and not request.user.is_authenticated:
            # Сохраняем URL, на который пользователь хотел попасть
            login_url = reverse('login')
            if request.path != login_url:
                # Добавляем параметр next для перенаправления после входа
                response = redirect_to_login(request.get_full_path(), login_url)
                if request.path.startswith(settings.MEDIA_URL):
                    add_never_cache_headers(response)
                return response
            else:
                return HttpResponseRedirect(login_url)
        
        response = self.get_response(request)
        return response
    
    def _is_public_url(self, path):
        """
        Проверяет, является ли URL публичным (не требующим аутентификации)
        """
        # Только служебные представления со своей обязательной Bearer-аутентификацией.
        service_paths = (
            r'/internal/mail/v1/(?:reminders|operations)/[0-9a-f-]{36}/check',
            r'/internal/flow/v1/(?:exchange|summaries/search)/',
            r'/internal/flow/v1/summaries/[0-9]+/',
            r'/internal/flow/v1/summaries/[0-9]+/link-operations/[0-9a-f-]{36}/reserve/',
            r'/internal/flow/v1/link-operations/[0-9a-f-]{36}/finish/',
        )
        if any(re.fullmatch(pattern, path) for pattern in service_paths):
            return True
        for public_url in self.public_urls:
            if path.startswith(public_url):
                return True
        return False
