"""
Django settings for Get Mango backend.

Supports environment-driven local development (SQLite optional), testing
(PostgreSQL or SQLite), and production (PostgreSQL required; fails clearly
if critical secrets or database configuration are missing).
"""

import os
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# Load backend/.env if present (local dev only; never commit real secrets)
load_dotenv(BASE_DIR / '.env')


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == '':
        return default
    return raw.strip().lower() in ('1', 'true', 'yes', 'on')


def _env_list(name: str, default: list[str] | None = None) -> list[str]:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == '':
        return list(default or [])
    return [item.strip() for item in raw.split(',') if item.strip()]


DJANGO_ENV = os.environ.get('DJANGO_ENV', '').strip().lower()
IS_RENDER = _env_bool('RENDER', default=False)
if not DJANGO_ENV:
    DJANGO_ENV = 'production' if IS_RENDER else 'development'
IS_PRODUCTION = DJANGO_ENV == 'production'
IS_LOCAL_DEV = DJANGO_ENV in ('development', 'dev', 'local') and not IS_RENDER

DEBUG = _env_bool('DJANGO_DEBUG', default=not IS_PRODUCTION)
if IS_PRODUCTION and DEBUG:
    raise ImproperlyConfigured('DJANGO_DEBUG must be False when DJANGO_ENV=production.')

SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY', '').strip()
if not SECRET_KEY:
    if IS_PRODUCTION:
        raise ImproperlyConfigured('DJANGO_SECRET_KEY is required in production.')
    SECRET_KEY = 'dev-only-insecure-get-mango-local-secret-key-change-in-production'

ALLOWED_HOSTS = _env_list(
    'DJANGO_ALLOWED_HOSTS',
    default=['.onrender.com', 'getmangoo.vercel.app'] if IS_PRODUCTION else ['localhost', '127.0.0.1', 'testserver', 'getmangoo.vercel.app'],
)
render_hostname = os.environ.get('RENDER_EXTERNAL_HOSTNAME', '').strip()
if render_hostname and render_hostname not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(render_hostname)
if IS_LOCAL_DEV:
    for local_host in ('localhost', '127.0.0.1', 'testserver'):
        if local_host not in ALLOWED_HOSTS:
            ALLOWED_HOSTS.append(local_host)
if IS_PRODUCTION and not ALLOWED_HOSTS:
    raise ImproperlyConfigured('DJANGO_ALLOWED_HOSTS must be configured in production.')

PUBLIC_SITE_URL = os.environ.get(
    'PUBLIC_SITE_URL',
    'https://getmangoo.vercel.app' if IS_PRODUCTION else 'http://localhost:5173',
).strip().rstrip('/')

CSRF_TRUSTED_ORIGINS = _env_list(
    'DJANGO_CSRF_TRUSTED_ORIGINS',
    default=['https://getmangoo.vercel.app'] if IS_PRODUCTION else ['http://localhost:5173', 'http://127.0.0.1:5173', 'http://localhost:8000', 'http://127.0.0.1:8000', 'https://getmangoo.vercel.app'],
)
if PUBLIC_SITE_URL and PUBLIC_SITE_URL not in CSRF_TRUSTED_ORIGINS:
    CSRF_TRUSTED_ORIGINS.append(PUBLIC_SITE_URL)
render_external_url = os.environ.get('RENDER_EXTERNAL_URL', '').strip().rstrip('/')
if render_external_url and render_external_url not in CSRF_TRUSTED_ORIGINS:
    CSRF_TRUSTED_ORIGINS.append(render_external_url)
if IS_LOCAL_DEV:
    for local_origin in ('http://localhost:5173', 'http://127.0.0.1:5173', 'http://localhost:8000', 'http://127.0.0.1:8000'):
        if local_origin not in CSRF_TRUSTED_ORIGINS:
            CSRF_TRUSTED_ORIGINS.append(local_origin)

# Separate-origin credentialed CORS (never allow wildcard "*" with credentials)
CORS_ALLOWED_ORIGINS = _env_list(
    'DJANGO_CORS_ALLOWED_ORIGINS',
    default=['https://getmangoo.vercel.app'] if IS_PRODUCTION else ['http://localhost:5173', 'http://127.0.0.1:5173', 'https://getmangoo.vercel.app'],
)
if IS_LOCAL_DEV:
    for local_cors in ('http://localhost:5173', 'http://127.0.0.1:5173'):
        if local_cors not in CORS_ALLOWED_ORIGINS:
            CORS_ALLOWED_ORIGINS.append(local_cors)
if PUBLIC_SITE_URL and PUBLIC_SITE_URL not in CORS_ALLOWED_ORIGINS and PUBLIC_SITE_URL != '*':
    CORS_ALLOWED_ORIGINS.append(PUBLIC_SITE_URL)
if '*' in CORS_ALLOWED_ORIGINS:
    raise ImproperlyConfigured('Wildcard "*" is not permitted in DJANGO_CORS_ALLOWED_ORIGINS with credentials enabled.')
CORS_ALLOW_CREDENTIALS = True


# Application definition
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'corsheaders',
    'rest_framework',
    'core',
    'accounts',
    'catalog',
    'cart',
    'orders',
    'manage_api',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'backend.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'backend.wsgi.application'
ASGI_APPLICATION = 'backend.asgi.application'


# Database configuration (supports Neon pooled & direct URLs + never falls back to SQLite in production!)
def _parse_database_url(url: str) -> dict:
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme in ('postgres', 'postgresql'):
        hostname = parsed.hostname or 'localhost'
        is_neon = hostname.endswith('.neon.tech')
        is_pooled = '-pooler.' in hostname

        options = {}
        for key, values in parse_qs(parsed.query, keep_blank_values=False).items():
            if values:
                options[key] = values[-1]
        if is_neon and 'sslmode' not in options:
            options['sslmode'] = 'require'

        default_conn_max_age = '0' if is_pooled else '60'
        cfg = {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': unquote(parsed.path.lstrip('/')),
            'USER': unquote(parsed.username or ''),
            'PASSWORD': unquote(parsed.password or ''),
            'HOST': hostname,
            'PORT': str(parsed.port or 5432),
            'CONN_MAX_AGE': int(os.environ.get('DB_CONN_MAX_AGE', default_conn_max_age)),
            'CONN_HEALTH_CHECKS': True,
        }
        if options:
            cfg['OPTIONS'] = options
        if is_pooled:
            # Required for PgBouncer transaction-mode pooling (e.g. Neon -pooler endpoint)
            cfg['DISABLE_SERVER_SIDE_CURSORS'] = True
        return cfg
    if scheme == 'sqlite':
        if IS_PRODUCTION:
            raise ImproperlyConfigured('SQLite is not permitted in production. Configure PostgreSQL via DATABASE_URL.')
        raw_path = unquote(parsed.path or '')
        if raw_path == '/:memory:' or raw_path == ':memory:':
            db_name = ':memory:'
        else:
            db_name = raw_path.lstrip('/') if os.name == 'nt' and raw_path.startswith('/') and len(raw_path) > 2 and raw_path[2] == ':' else raw_path
        return {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': db_name or str(BASE_DIR / 'db.sqlite3'),
            'OPTIONS': {'timeout': 20},
        }
    raise ImproperlyConfigured(f'Unsupported DATABASE_URL scheme: {scheme}')


def _sqlite_default_db() -> dict:
    return {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
        'OPTIONS': {'timeout': 20},
    }


DATABASE_URL = os.environ.get('DATABASE_URL', '').strip()
USE_REMOTE_DATABASE_IN_DEV = _env_bool('USE_REMOTE_DATABASE_IN_DEV', default=False)
_database_scheme = urlparse(DATABASE_URL).scheme.lower() if DATABASE_URL else ''

if IS_PRODUCTION:
    if not DATABASE_URL:
        raise ImproperlyConfigured('DATABASE_URL (PostgreSQL) is required when DJANGO_ENV=production.')
    DATABASES = {'default': _parse_database_url(DATABASE_URL)}
elif IS_LOCAL_DEV:
    # Localhost uses SQLite by default even if production Postgres credentials exist in .env.
    # Opt in explicitly with USE_REMOTE_DATABASE_IN_DEV=True to target DATABASE_URL locally.
    if _database_scheme == 'sqlite':
        DATABASES = {'default': _parse_database_url(DATABASE_URL)}
    elif DATABASE_URL and USE_REMOTE_DATABASE_IN_DEV:
        DATABASES = {'default': _parse_database_url(DATABASE_URL)}
    else:
        DATABASES = {'default': _sqlite_default_db()}
elif DATABASE_URL:
    DATABASES = {'default': _parse_database_url(DATABASE_URL)}
else:
    DATABASES = {'default': _sqlite_default_db()}

AUTH_USER_MODEL = 'accounts.User'

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 4}},
]

PASSWORD_RESET_TIMEOUT = int(os.environ.get('PASSWORD_RESET_TIMEOUT', '3600'))  # 1 hour

# Google Identity Services (Sign in with Google) — public OAuth 2.0 Web Client ID
GOOGLE_OAUTH_CLIENT_ID = os.environ.get('GOOGLE_OAUTH_CLIENT_ID', '').strip()


# Cache (used for rate limiting)
CACHE_BACKEND = os.environ.get('CACHE_BACKEND', 'database' if IS_PRODUCTION else 'locmem').strip().lower()
if CACHE_BACKEND == 'redis':
    REDIS_URL = os.environ.get('REDIS_URL', '').strip()
    if not REDIS_URL:
        raise ImproperlyConfigured('REDIS_URL is required when CACHE_BACKEND=redis.')
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.redis.RedisCache',
            'LOCATION': REDIS_URL,
        }
    }
elif CACHE_BACKEND == 'database':
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.db.DatabaseCache',
            'LOCATION': 'getmango_cache_table',
        }
    }
else:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'getmango-local-cache',
        }
    }

RATE_LIMIT_ENABLED = _env_bool('RATE_LIMIT_ENABLED', default=True)


# Sessions, CSRF & Security
SESSION_ENGINE = 'django.contrib.sessions.backends.db'
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_AGE = int(os.environ.get('SESSION_COOKIE_AGE', str(14 * 24 * 60 * 60)))
SESSION_COOKIE_SAMESITE = os.environ.get('SESSION_COOKIE_SAMESITE', 'Lax')
SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', default=IS_PRODUCTION)

CSRF_COOKIE_HTTPONLY = False  # Frontend reads csrftoken cookie for X-CSRFToken header
CSRF_COOKIE_SAMESITE = os.environ.get('CSRF_COOKIE_SAMESITE', 'Lax')
CSRF_COOKIE_SECURE = _env_bool('CSRF_COOKIE_SECURE', default=IS_PRODUCTION)

SECURE_SSL_REDIRECT = _env_bool('SECURE_SSL_REDIRECT', default=IS_PRODUCTION)
SECURE_HSTS_SECONDS = int(os.environ.get('SECURE_HSTS_SECONDS', '31536000' if IS_PRODUCTION else '0'))
SECURE_HSTS_INCLUDE_SUBDOMAINS = IS_PRODUCTION
SECURE_HSTS_PRELOAD = False
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = 'same-origin'
X_FRAME_OPTIONS = 'DENY'

if _env_bool('TRUST_X_FORWARDED_PROTO', default=IS_PRODUCTION):
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

TRUSTED_PROXY_COUNT = int(os.environ.get('TRUSTED_PROXY_COUNT', '1' if IS_PRODUCTION else '0'))


# Internationalization
LANGUAGE_CODE = 'en-in'
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = True
USE_TZ = True


# Static & Media files (supports Neon S3-compatible Object Storage when AWS_* vars are set)
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [BASE_DIR / 'static']
MEDIA_URL = '/media/'
media_root_env = os.environ.get('MEDIA_ROOT', '').strip()
if IS_PRODUCTION and not media_root_env:
    MEDIA_ROOT = BASE_DIR / 'media'
else:
    MEDIA_ROOT = Path(media_root_env) if media_root_env else BASE_DIR / 'media'
MAX_IMAGE_UPLOAD_MB = int(os.environ.get('MAX_IMAGE_UPLOAD_MB', '5'))

AWS_ENDPOINT_URL_S3 = os.environ.get('AWS_ENDPOINT_URL_S3', '').strip()
AWS_ACCESS_KEY_ID = os.environ.get('AWS_ACCESS_KEY_ID', '').strip()
AWS_SECRET_ACCESS_KEY = os.environ.get('AWS_SECRET_ACCESS_KEY', '').strip()
AWS_REGION = os.environ.get('AWS_REGION', 'ap-southeast-1').strip()
NEON_STORAGE_BUCKET = os.environ.get('NEON_STORAGE_BUCKET', 'assets').strip()
USE_REMOTE_STORAGE_IN_DEV = _env_bool('USE_REMOTE_STORAGE_IN_DEV', default=False)
_has_neon_storage_creds = bool(AWS_ENDPOINT_URL_S3 and AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY)
USE_NEON_OBJECT_STORAGE = _has_neon_storage_creds and (not IS_LOCAL_DEV or USE_REMOTE_STORAGE_IN_DEV)

if USE_NEON_OBJECT_STORAGE:
    DEFAULT_FILE_STORAGE_CONFIG = {
        'BACKEND': 'storages.backends.s3.S3Storage',
        'OPTIONS': {
            'access_key': AWS_ACCESS_KEY_ID,
            'secret_key': AWS_SECRET_ACCESS_KEY,
            'bucket_name': NEON_STORAGE_BUCKET,
            'endpoint_url': AWS_ENDPOINT_URL_S3,
            'region_name': AWS_REGION,
            'addressing_style': 'path',
            'signature_version': 's3v4',
            'default_acl': None,
            'querystring_auth': True,
            'querystring_expire': 3600,
            'file_overwrite': False,
            'object_parameters': {
                'CacheControl': 'private, max-age=3600',
            },
        },
    }
else:
    DEFAULT_FILE_STORAGE_CONFIG = {
        'BACKEND': 'django.core.files.storage.FileSystemStorage',
    }

STORAGES = {
    'default': DEFAULT_FILE_STORAGE_CONFIG,
    'staticfiles': {
        'BACKEND': (
            'whitenoise.storage.CompressedManifestStaticFilesStorage'
            if IS_PRODUCTION
            else 'whitenoise.storage.CompressedStaticFilesStorage'
        ),
    },
}

# Built React SPA directory (optional single-origin serving)
FRONTEND_DIST_DIR = Path(
    os.environ.get('FRONTEND_DIST_DIR', str(BASE_DIR.parent / 'frontend' / 'dist'))
)


# Django REST Framework
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.SessionAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.AllowAny',
    ],
    'DEFAULT_RENDERER_CLASSES': [
        'rest_framework.renderers.JSONRenderer',
    ],
    'EXCEPTION_HANDLER': 'core.exceptions.custom_exception_handler',
}


# Email (Django 6.1 MAILERS API)
EMAIL_MODE = os.environ.get('EMAIL_MODE', 'smtp' if IS_PRODUCTION else 'file').strip().lower()
DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', 'Get Mango <no-reply@example.invalid>').strip()
OWNER_ALERT_EMAILS = _env_list('OWNER_ALERT_EMAILS', default=[])

if EMAIL_MODE == 'smtp':
    email_host = os.environ.get('EMAIL_HOST', '').strip()
    if not email_host:
        if IS_PRODUCTION:
            # Allow disabled email in production when OWNER_ALERT_EMAILS is unset; use dummy or configure SMTP explicitly
            raise ImproperlyConfigured('EMAIL_HOST is required when EMAIL_MODE=smtp.')
    MAILERS = {
        'default': {
            'BACKEND': 'django.core.mail.backends.smtp.EmailBackend',
            'OPTIONS': {
                'host': email_host,
                'port': int(os.environ.get('EMAIL_PORT', '587')),
                'username': os.environ.get('EMAIL_HOST_USER', ''),
                'password': os.environ.get('EMAIL_HOST_PASSWORD', ''),
                'use_tls': _env_bool('EMAIL_USE_TLS', default=True),
                'use_ssl': _env_bool('EMAIL_USE_SSL', default=False),
                'timeout': 15,
            },
        }
    }
elif EMAIL_MODE == 'file':
    email_file_path = os.environ.get('EMAIL_FILE_PATH', 'sent_emails').strip()
    target_path = Path(email_file_path)
    if not target_path.is_absolute():
        target_path = BASE_DIR / target_path
    target_path.mkdir(parents=True, exist_ok=True)
    MAILERS = {
        'default': {
            'BACKEND': 'django.core.mail.backends.filebased.EmailBackend',
            'OPTIONS': {
                'file_path': str(target_path),
            },
        }
    }
elif EMAIL_MODE == 'console':
    MAILERS = {
        'default': {
            'BACKEND': 'django.core.mail.backends.console.EmailBackend',
        }
    }
else:
    MAILERS = {
        'default': {
            'BACKEND': 'django.core.mail.backends.dummy.EmailBackend',
        }
    }


# Minimal privacy-safe logging (no customer emails, phones, addresses, or tokens)
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'concise': {
            'format': '[{asctime}] {levelname} {name}: {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'concise',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': os.environ.get('LOG_LEVEL', 'INFO'),
    },
    'loggers': {
        'django.security': {
            'handlers': ['console'],
            'level': 'WARNING',
            'propagate': False,
        },
    },
}

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
