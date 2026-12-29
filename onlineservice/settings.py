"""
Django settings for onlineservice project.
"""

from pathlib import Path
from datetime import date
from decouple import config
import os
import sys

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = config('SECRET_KEY')

# SECURITY WARNING: don't run with debug turned on in production!
# Default False — fail-safe if .env is missing or DEBUG is unset.
# For local development set DEBUG=True explicitly in .env.
DEBUG = config('DEBUG', default=False, cast=bool)

ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='localhost,127.0.0.1', cast=lambda v: [s.strip() for s in v.split(',')])

# Application definition
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',

    # Third-party
    'easyaudit',

    # Local apps
    'insurance_requests',
    'summaries',
    'backup',
    'flow_mail',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'onlineservice.middleware.DomainRoutingMiddleware',  # Domain routing middleware
    'onlineservice.middleware.HTTPSSecurityMiddleware',  # HTTPS security headers middleware
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'insurance_requests.middleware.AuthenticationMiddleware',
    'summaries.middleware.CurrentUserMiddleware',
    # easy-audit middleware должна стоять после auth — иначе не увидит request.user
    'easyaudit.middleware.easyaudit.EasyAuditMiddleware',
]

ROOT_URLCONF = 'onlineservice.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'onlineservice.context_processors.navigation_context',
            ],
        },
    },
]

WSGI_APPLICATION = 'onlineservice.wsgi.application'

# Database
DATABASES = {
    'default': {
        'ENGINE': config('DB_ENGINE', default='django.db.backends.sqlite3'),
        'NAME': config('DB_NAME', default=BASE_DIR / 'db.sqlite3'),
        'USER': config('DB_USER', default=''),
        'PASSWORD': config('DB_PASSWORD', default=''),
        'HOST': config('DB_HOST', default=''),
        'PORT': config('DB_PORT', default=''),

    }
}

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Internationalization
LANGUAGE_CODE = 'ru-ru'
TIME_ZONE = 'Europe/Moscow'
USE_I18N = True
USE_TZ = True

# Static files (CSS, JavaScript, Images)
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [
    BASE_DIR / 'static',
]

# Хеш содержимого в именах статических файлов (custom.css → custom.3f2a….css): nginx кэширует
# /static/ на год, и без хеша браузеры не видят обновлённые CSS/JS и логотипы до жёсткого обновления.
# В тестах манифест не собирается (collectstatic не запускается), поэтому там обычное хранилище.
RUNNING_TESTS = len(sys.argv) > 1 and sys.argv[1] == 'test'
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': (
            'django.contrib.staticfiles.storage.StaticFilesStorage'
            if RUNNING_TESTS
            else 'django.contrib.staticfiles.storage.ManifestStaticFilesStorage'
        ),
    },
}

# Media files
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'
# Production Nginx выдаёт файл через internal location после проверки сессии.
# Без Nginx (локальный runserver) используем защищённый FileResponse.
PROTECTED_MEDIA_USE_X_ACCEL_REDIRECT = config(
    'PROTECTED_MEDIA_USE_X_ACCEL_REDIRECT', default=False, cast=bool
)

# Шаблон ответа страховщика V2 (docs/improvement_plans/insurer_response_v2.md). False — всё новое (комплект
# для страховщика, блоки «Осмотр / Риски РНПК / Перевозка», их проверки) видит только суперпользователь.
# True — шаблон V2 для всех сотрудников; свод Excel V2 при этом остаётся у суперпользователя.
# Открыт сотрудникам 2026-10-07 (решение владельца). В тестах по умолчанию выключен: оба режима
# проверяются явно через override_settings.
RESPONSE_TEMPLATE_V2_FOR_ALL = config('RESPONSE_TEMPLATE_V2_FOR_ALL', default=not RUNNING_TESTS, cast=bool)
# Дата переключения (ГГГГ-ММ-ДД): строгие проверки блоков — только для заявок, созданных с этой даты;
# ответы на запросы, разосланные раньше со старым шаблоном, загружаются как прежде. Пусто — для всех заявок.
RESPONSE_TEMPLATE_V2_SINCE = config('RESPONSE_TEMPLATE_V2_SINCE', default='' if RUNNING_TESTS else '2026-10-08')
# Монтаж/демонтаж самой спецтехники: обязательный блок для заявок с фактической даты запуска.
# Не вычислять от сегодняшнего дня. Неверная/пустая дата останавливает запуск, а не ослабляет проверки.
EQUIPMENT_ASSEMBLY_SINCE = config('EQUIPMENT_ASSEMBLY_SINCE', default='2026-11-10', cast=date.fromisoformat)

# Срок ответа страховщика: N рабочих часов от загрузки заявки (core.business_time).
# Рабочее время по Москве: начало дня и конец по дням недели (Пн=0); в сокращённый
# предпраздничный день конец на час раньше. Суббота/воскресенье работают только
# как рабочие дни по переносу из производственного календаря.
RESPONSE_DEADLINE_WORK_HOURS = config('RESPONSE_DEADLINE_WORK_HOURS', default=4, cast=float)
WORKDAY_START_HOUR = 10
WORKDAY_END_HOURS = {0: 18, 1: 18, 2: 18, 3: 18, 4: 17, 5: 18, 6: 18}
# Производственный календарь РФ; в тестах без сети — считаем по неделе и праздникам ТК
PRODUCTION_CALENDAR_URL = '' if RUNNING_TESTS else config(
    'PRODUCTION_CALENDAR_URL', default='https://isdayoff.ru/api/getdata?year={year}&pre=1'
)

if RUNNING_TESTS:
    # Импорт ответов СК сохраняет исходные файлы — в тестах они не должны попадать в media/
    import tempfile
    MEDIA_ROOT = Path(tempfile.mkdtemp(prefix='insflow-test-media-'))

# Default primary key field type
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Authentication settings
LOGIN_URL = '/login/'
LOGIN_REDIRECT_URL = '/'
LOGOUT_REDIRECT_URL = '/login/'

# Login security settings (anti-bruteforce / anti-enumeration support)
LOGIN_RATE_LIMIT_ENABLED = config('LOGIN_RATE_LIMIT_ENABLED', default=True, cast=bool)
LOGIN_MAX_ATTEMPTS = config('LOGIN_MAX_ATTEMPTS', default=5, cast=int)
LOGIN_MAX_ATTEMPTS_PER_IP = config('LOGIN_MAX_ATTEMPTS_PER_IP', default=20, cast=int)
LOGIN_ATTEMPT_WINDOW_SECONDS = config('LOGIN_ATTEMPT_WINDOW_SECONDS', default=900, cast=int)
LOGIN_LOCKOUT_SECONDS = config('LOGIN_LOCKOUT_SECONDS', default=900, cast=int)
LOGIN_RATE_LIMIT_TRUST_X_FORWARDED_FOR = config(
    'LOGIN_RATE_LIMIT_TRUST_X_FORWARDED_FOR',
    default=False,
    cast=bool
)

# Session settings
SESSION_COOKIE_AGE = 3600  # 1 hour
SESSION_SAVE_EVERY_REQUEST = True
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = config('SESSION_COOKIE_SAMESITE', default='Lax')

# HTTPS Security settings - Environment controlled
ENABLE_HTTPS = config('ENABLE_HTTPS', default=False, cast=bool)

# SSL Redirect - only enable if HTTPS is enabled
SECURE_SSL_REDIRECT = config('SECURE_SSL_REDIRECT', default=False, cast=bool) and ENABLE_HTTPS

# HSTS (HTTP Strict Transport Security) settings
SECURE_HSTS_SECONDS = config('SECURE_HSTS_SECONDS', default=0 if not ENABLE_HTTPS else 31536000, cast=int)
SECURE_HSTS_INCLUDE_SUBDOMAINS = config('SECURE_HSTS_INCLUDE_SUBDOMAINS', default=ENABLE_HTTPS, cast=bool)
SECURE_HSTS_PRELOAD = config('SECURE_HSTS_PRELOAD', default=ENABLE_HTTPS, cast=bool)

# Additional HTTPS security headers
SECURE_REFERRER_POLICY = config('SECURE_REFERRER_POLICY', default='strict-origin-when-cross-origin')
SECURE_CROSS_ORIGIN_OPENER_POLICY = config('SECURE_CROSS_ORIGIN_OPENER_POLICY', default='same-origin')

# Proxy SSL header for reverse proxy setups (Nginx)
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https') if ENABLE_HTTPS else None

# Basic security settings (always enabled)
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'

# Additional security headers for HTTPS
if ENABLE_HTTPS:
    # Force HTTPS for admin and other sensitive areas
    SECURE_REDIRECT_EXEMPT = config('SECURE_REDIRECT_EXEMPT', default='', cast=lambda v: [s.strip() for s in v.split(',') if s.strip()])
    
    # SSL certificate validation (for production)
    USE_TLS = True
    
    # Logging for HTTPS-specific events
    HTTPS_LOGGING_ENABLED = config('HTTPS_LOGGING_ENABLED', default=True, cast=bool)
else:
    HTTPS_LOGGING_ENABLED = False

# Configure session and CSRF security based on HTTPS settings
SESSION_COOKIE_SECURE = config('SESSION_COOKIE_SECURE', default=ENABLE_HTTPS, cast=bool)
CSRF_COOKIE_SECURE = config('CSRF_COOKIE_SECURE', default=ENABLE_HTTPS, cast=bool)

# Session and CSRF cookie names for HTTPS
if ENABLE_HTTPS:
    SESSION_COOKIE_NAME = config('SESSION_COOKIE_NAME', default='sessionid_secure')
    CSRF_COOKIE_NAME = config('CSRF_COOKIE_NAME', default='csrftoken_secure')
    
    # CSRF trusted origins configuration
    CSRF_TRUSTED_ORIGINS = config('CSRF_TRUSTED_ORIGINS', default='', cast=lambda v: [s.strip() for s in v.split(',') if s.strip()])
    
    # Auto-generate CSRF trusted origins from ALLOWED_HOSTS if not specified
    if not CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS = [f'https://{host}' for host in ALLOWED_HOSTS if host not in ['localhost', '127.0.0.1', '*']]
else:
    SESSION_COOKIE_NAME = config('SESSION_COOKIE_NAME', default='sessionid')
    CSRF_COOKIE_NAME = config('CSRF_COOKIE_NAME', default='csrftoken')

# Content Security Policy (basic)
CSP_DEFAULT_SRC = config('CSP_DEFAULT_SRC', default="'self'")
CSP_SCRIPT_SRC = config('CSP_SCRIPT_SRC', default="'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com")
CSP_STYLE_SRC = config('CSP_STYLE_SRC', default="'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com")
CSP_IMG_SRC = config('CSP_IMG_SRC', default="'self' data:")
CSP_FONT_SRC = config('CSP_FONT_SRC', default="'self' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com")
CSP_CONNECT_SRC = config('CSP_CONNECT_SRC', default="'self'")
CSP_FRAME_ANCESTORS = config('CSP_FRAME_ANCESTORS', default="'none'")

# CSRF settings
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = config('CSRF_COOKIE_SAMESITE', default='Lax')

# Logging
os.makedirs(BASE_DIR / 'logs', exist_ok=True)

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {process:d} {thread:d} {message}',
            'style': '{',
        },
        'domain_format': {
            'format': '{levelname} {asctime} [{name}] {message}',
            'style': '{',
        },
    },
    'handlers': {
        'file': {
            'level': 'INFO',
            'class': 'logging.FileHandler',
            'filename': BASE_DIR / 'logs' / 'django.log',
            'formatter': 'verbose',
        },
        'console': {
            'level': 'DEBUG',
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
        'multiple_upload_file': {
            'level': 'DEBUG',
            'class': 'logging.FileHandler',
            'filename': BASE_DIR / 'logs' / 'multiple_upload.log',
            'formatter': 'verbose',
        },
        'landing_file': {
            'level': 'INFO',
            'class': 'logging.FileHandler',
            'filename': BASE_DIR / 'logs' / 'landing.log',
            'formatter': 'domain_format',
        },
        'domain_routing_file': {
            'level': 'INFO',
            'class': 'logging.FileHandler',
            'filename': BASE_DIR / 'logs' / 'domain_routing.log',
            'formatter': 'domain_format',
        },
        'security_file': {
            'level': 'WARNING',
            'class': 'logging.FileHandler',
            'filename': BASE_DIR / 'logs' / 'security.log',
            'formatter': 'verbose',
        },
        'https_file': {
            'level': 'INFO',
            'class': 'logging.FileHandler',
            'filename': BASE_DIR / 'logs' / 'https.log',
            'formatter': 'domain_format',
        },
        'backup_file': {
            'level': 'INFO',
            'class': 'logging.FileHandler',
            'filename': BASE_DIR / 'logs' / 'backup.log',
            'formatter': 'verbose',
        },
    },
    'root': {
        'handlers': ['console', 'file'],
        'level': 'INFO',
    },
    'loggers': {
        'django': {
            'handlers': ['console', 'file'],
            'level': 'INFO',
            'propagate': False,
        },
        'django.security': {
            'handlers': ['console', 'security_file'],
            'level': 'WARNING',
            'propagate': False,
        },
        'core': {
            'handlers': ['console', 'file'],
            'level': 'DEBUG',
            'propagate': False,
        },
        'summaries.excel_export': {
            'handlers': ['console', 'file'],
            'level': 'INFO',
            'propagate': False,
        },
        'summaries.services.multiple_file_processor': {
            'handlers': ['console', 'file', 'multiple_upload_file'],
            'level': 'DEBUG',
            'propagate': False,
        },
        'onlineservice.middleware': {
            'handlers': ['console', 'domain_routing_file'],
            'level': 'INFO',
            'propagate': False,
        },
        'onlineservice.views': {
            'handlers': ['console', 'landing_file'],
            'level': 'INFO',
            'propagate': False,
        },
        'django.security.csrf': {
            'handlers': ['console', 'security_file', 'https_file'],
            'level': 'WARNING',
            'propagate': False,
        },
        'django.request': {
            'handlers': ['console', 'security_file', 'https_file'],
            'level': 'WARNING',
            'propagate': False,
        },
        'backup.send_backup_to_vk': {
            'handlers': ['console', 'backup_file'],
            'level': 'INFO',
            'propagate': False,
        },
        'backup.purge_audit_log': {
            'handlers': ['console', 'backup_file'],
            'level': 'INFO',
            'propagate': False,
        },
        'backup.rotate_logs': {
            'handlers': ['console', 'backup_file'],
            'level': 'INFO',
            'propagate': False,
        },
    },
}

# File upload settings
FILE_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024  # 10MB
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024  # 10MB

# VK backup delivery (daily DB dump sent to a personal chat via community token)
VK_BACKUP_TOKEN = config('VK_BACKUP_TOKEN', default='')
VK_BACKUP_PEER_ID = config('VK_BACKUP_PEER_ID', default='')
VK_API_VERSION = config('VK_API_VERSION', default='5.199')

# ---------------------------------------------------------------------------
# django-easy-audit: журнал действий пользователей в Django admin
# ---------------------------------------------------------------------------
# Логин/логаут — пишутся в LoginEvent.
# Создание/изменение/удаление любых моделей — в CRUDEvent (с diff'ом полей).
# HTTP-запросы — в RequestEvent (объёмно, чистится ежедневно через cron).
DJANGO_EASY_AUDIT_WATCH_LOGIN_EVENTS = True
DJANGO_EASY_AUDIT_WATCH_MODEL_EVENTS = True
DJANGO_EASY_AUDIT_WATCH_REQUEST_EVENTS = True

# Не логируем системные модели и наш собственный StatusEvent
# (StatusEvent уже сам пишет аудит смен статусов через сигналы — иначе будет
# дублирование. easy-audit'овские модели исключены пакетом по умолчанию).
DJANGO_EASY_AUDIT_UNREGISTERED_CLASSES_EXTRA = [
    'sessions.Session',
    'admin.LogEntry',
    'contenttypes.ContentType',
    'auth.Permission',
    'summaries.StatusEvent',
    # Строки правок создаются пакетно при сохранении заявки; отдельный аудит
    # их дублировал бы и так уже трекаемое создание заявки.
    'insurance_requests.RequestFieldEdit',
    # Дневной агрегат, который сам строится из журналов easy-audit.
    'summaries.UserDailyActivity',
    'summaries.PolicyHandoffCode',
    # The request-scoped journal owns this data. Never copy snapshots into easy-audit.
    'flow_mail.Dispatch', 'flow_mail.Letter', 'flow_mail.Item', 'flow_mail.SavedEdit',
    'flow_mail.Decision', 'flow_mail.ExternalMark', 'flow_mail.UploadBatch',
]

# Не пишем RequestEvent на статику, healthcheck и landing-health,
# иначе RequestEvent растёт со скоростью прометеевских скрейпов.
DJANGO_EASY_AUDIT_UNREGISTERED_URLS_EXTRA = [
    r'^/static/',
    r'^/media/',
    r'^/healthz/',
    r'^/landing/health/',
    r'^/admin/jsi18n/',
    r'^/internal/flow/v1/',
    r'^/internal/mail/v1/', r'^/flow-mail/',
    r'^/favicon\.ico$',
]

# Domain configuration for multi-domain support
MAIN_DOMAINS = config('MAIN_DOMAINS', default='insflow.tw1.su', cast=lambda v: [s.strip() for s in v.split(',')])
SUBDOMAINS = config('SUBDOMAINS', default='zs.insflow.tw1.su', cast=lambda v: [s.strip() for s in v.split(',')])

# All supported domains (for validation and logging)
ALL_SUPPORTED_DOMAINS = MAIN_DOMAINS + SUBDOMAINS

# Development domains
DEVELOPMENT_DOMAINS = ['localhost', '127.0.0.1', 'testserver']

# Закрытый обмен ЗС → «Полисы». Включается после настройки обоих модулей.
FLOW_HANDOFF_ENABLED = config('FLOW_HANDOFF_ENABLED', default=False, cast=bool)
FLOW_SERVICE_TOKEN = config('FLOW_SERVICE_TOKEN', default='')
FLOW_POLIS_BASE_URL = config('FLOW_POLIS_BASE_URL', default='https://polis.insflow.ru')
FLOW_HANDOFF_GROUP = config('FLOW_HANDOFF_GROUP', default='')

FLOW_SEIZED_LINK_ENABLED = config('FLOW_SEIZED_LINK_ENABLED', default=False, cast=bool)

# Insurer mail. Both switches are opt-in. The ledger remains available for reconciliation.
FLOW_MAIL_ENABLED = config('FLOW_MAIL_ENABLED', default=False, cast=bool)
FLOW_MAIL_SEND_ENABLED = config('FLOW_MAIL_SEND_ENABLED', default=False, cast=bool)
# A live deployment must explicitly leave the restricted rollout to allow all staff.
FLOW_MAIL_OWNER_ONLY = config('FLOW_MAIL_OWNER_ONLY', default=FLOW_MAIL_SEND_ENABLED, cast=bool)
FLOW_MAIL_OWNER_ID = config('FLOW_MAIL_OWNER_ID', default=0, cast=int)
# The sender group and the obligation to verify recipients are independent.
FLOW_MAIL_REVIEW_REQUIRED = config('FLOW_MAIL_REVIEW_REQUIRED', default=True, cast=bool)
FLOW_MAIL_API_URL = config('FLOW_MAIL_API_URL', default='')
FLOW_MAIL_API_TOKEN = config('FLOW_MAIL_API_TOKEN', default='')
FLOW_MAIL_CHECK_TOKEN = config('FLOW_MAIL_CHECK_TOKEN', default='')
FLOW_MAIL_EXECUTOR = config('FLOW_MAIL_EXECUTOR', default='polis')
FLOW_MAIL_EXECUTORS = {}
FLOW_MAIL_SCOPE_TOKENS = {
    scope: config('FLOW_MAIL_' + scope.upper() + '_TOKEN', default='')
    for scope in ('resolve', 'upload', 'prepare', 'confirm', 'read', 'cancel')
}
