web: gunicorn backend.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers 3 --timeout 60
release: python manage.py migrate --noinput && python manage.py createcachetable && python manage.py collectstatic --noinput
