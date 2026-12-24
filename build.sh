#!/usr/bin/env bash
# Render Build Command: bash build.sh
set -o errexit

pip install --upgrade pip
pip install -r requirements.txt
python manage.py collectstatic --noinput

# Neon best practice: run migrations and cache table creation on the direct (unpooled) connection
if [ -n "${DATABASE_URL_UNPOOLED:-}" ]; then
  DATABASE_URL="$DATABASE_URL_UNPOOLED" python manage.py migrate --noinput
  DATABASE_URL="$DATABASE_URL_UNPOOLED" python manage.py createcachetable
else
  python manage.py migrate --noinput
  python manage.py createcachetable
fi
