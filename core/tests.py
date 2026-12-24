import importlib
import os
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase


def _reload_settings(env_overrides: dict[str, str]):
    base_env = {
        'DJANGO_ENV': 'development',
        'DJANGO_DEBUG': '',
        'RENDER': '',
        'DATABASE_URL': '',
        'USE_REMOTE_DATABASE_IN_DEV': '',
        'USE_REMOTE_STORAGE_IN_DEV': '',
        'DJANGO_SECRET_KEY': 'test-secret-key-' + ('x' * 50),
        'DJANGO_ALLOWED_HOSTS': '',
        'DJANGO_CSRF_TRUSTED_ORIGINS': '',
        'DJANGO_CORS_ALLOWED_ORIGINS': '',
        'PUBLIC_SITE_URL': '',
        'EMAIL_MODE': 'dummy',
        'AWS_ENDPOINT_URL_S3': '',
        'AWS_ACCESS_KEY_ID': '',
        'AWS_SECRET_ACCESS_KEY': '',
    }
    base_env.update(env_overrides)
    # Prevent python-dotenv from injecting backend/.env keys during isolated mode tests
    with patch('dotenv.load_dotenv', return_value=False), patch.dict(os.environ, base_env, clear=True):
        import backend.settings as settings_mod
        return importlib.reload(settings_mod)


class EnvironmentSettingsTests(SimpleTestCase):
    def tearDown(self):
        # Reload settings with real environment restored after each test
        import backend.settings as settings_mod
        importlib.reload(settings_mod)

    def test_localhost_uses_sqlite_and_local_media_even_when_remote_creds_exist(self):
        s = _reload_settings({
            'DJANGO_ENV': 'development',
            'DATABASE_URL': 'postgresql://user:pass@ep-demo-pooler.c-1.ap-southeast-1.aws.neon.tech/neondb',
            'AWS_ENDPOINT_URL_S3': 'https://demo.storage.neon.tech',
            'AWS_ACCESS_KEY_ID': 'key',
            'AWS_SECRET_ACCESS_KEY': 'secret',
            'DJANGO_CSRF_TRUSTED_ORIGINS': 'https://getmangoo.vercel.app',
            'DJANGO_CORS_ALLOWED_ORIGINS': 'https://getmangoo.vercel.app',
            'DJANGO_ALLOWED_HOSTS': 'getmangoo.vercel.app',
        })
        self.assertTrue(s.IS_LOCAL_DEV)
        self.assertFalse(s.IS_PRODUCTION)
        self.assertEqual(s.DATABASES['default']['ENGINE'], 'django.db.backends.sqlite3')
        self.assertEqual(s.STORAGES['default']['BACKEND'], 'django.core.files.storage.FileSystemStorage')
        self.assertFalse(s.USE_NEON_OBJECT_STORAGE)
        self.assertIn('localhost', s.ALLOWED_HOSTS)
        self.assertIn('127.0.0.1', s.ALLOWED_HOSTS)
        self.assertIn('http://localhost:5173', s.CSRF_TRUSTED_ORIGINS)
        self.assertIn('http://127.0.0.1:8000', s.CSRF_TRUSTED_ORIGINS)
        self.assertIn('http://localhost:5173', s.CORS_ALLOWED_ORIGINS)

    def test_localhost_respects_explicit_sqlite_memory_url_and_remote_opt_in(self):
        mem = _reload_settings({
            'DJANGO_ENV': 'development',
            'DATABASE_URL': 'sqlite:///:memory:',
        })
        self.assertEqual(mem.DATABASES['default']['ENGINE'], 'django.db.backends.sqlite3')
        self.assertEqual(mem.DATABASES['default']['NAME'], ':memory:')

        remote = _reload_settings({
            'DJANGO_ENV': 'development',
            'DATABASE_URL': 'postgresql://user:pass@ep-demo-pooler.c-1.ap-southeast-1.aws.neon.tech/neondb',
            'USE_REMOTE_DATABASE_IN_DEV': 'True',
            'AWS_ENDPOINT_URL_S3': 'https://demo.storage.neon.tech',
            'AWS_ACCESS_KEY_ID': 'key',
            'AWS_SECRET_ACCESS_KEY': 'secret',
            'USE_REMOTE_STORAGE_IN_DEV': 'True',
        })
        self.assertEqual(remote.DATABASES['default']['ENGINE'], 'django.db.backends.postgresql')
        self.assertTrue(remote.DATABASES['default'].get('DISABLE_SERVER_SIDE_CURSORS'))
        self.assertTrue(remote.USE_NEON_OBJECT_STORAGE)

    def test_render_auto_enables_production_and_requires_postgres(self):
        with self.assertRaises(ImproperlyConfigured):
            _reload_settings({
                'DJANGO_ENV': '',
                'RENDER': 'true',
                'DATABASE_URL': 'sqlite:///db.sqlite3',
            })

        prod = _reload_settings({
            'DJANGO_ENV': '',
            'RENDER': 'true',
            'RENDER_EXTERNAL_HOSTNAME': 'getmango-backend.onrender.com',
            'RENDER_EXTERNAL_URL': 'https://getmango-backend.onrender.com',
            'DATABASE_URL': 'postgresql://user:pass@ep-demo-pooler.c-1.ap-southeast-1.aws.neon.tech/neondb',
            'AWS_ENDPOINT_URL_S3': 'https://demo.storage.neon.tech',
            'AWS_ACCESS_KEY_ID': 'key',
            'AWS_SECRET_ACCESS_KEY': 'secret',
        })
        self.assertTrue(prod.IS_PRODUCTION)
        self.assertFalse(prod.IS_LOCAL_DEV)
        self.assertFalse(prod.DEBUG)
        self.assertEqual(prod.DATABASES['default']['ENGINE'], 'django.db.backends.postgresql')
        self.assertTrue(prod.USE_NEON_OBJECT_STORAGE)
        self.assertIn('getmango-backend.onrender.com', prod.ALLOWED_HOSTS)
        self.assertIn('https://getmango-backend.onrender.com', prod.CSRF_TRUSTED_ORIGINS)
        self.assertIn('https://getmangoo.vercel.app', prod.CORS_ALLOWED_ORIGINS)
