# Pinned patch tag: rebuilds don't change Python under you. Every dependency ships a
# manylinux wheel (psycopg2-binary, pillow, numpy, granian), so no apt build tools
FROM python:3.12.13-slim-bookworm

# Poetry installs straight into the image's Python (no virtualenv)
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    POETRY_VIRTUALENVS_CREATE=false \
    POETRY_NO_INTERACTION=1

WORKDIR /app

RUN pip install --no-cache-dir poetry==2.1.3

# Dependency files first, so this layer is cached until they change
COPY pyproject.toml poetry.lock poetry.toml /app/
RUN poetry install --without dev --no-root --no-ansi && rm -rf ~/.cache/pypoetry

COPY . /app/

# settings refuse to import without these; dummy values live only in this RUN
# (the real ones come from env_file at runtime). APP_DEBUG=True skips the prod-only checks.
RUN APP_DEBUG=True \
    DJANGO_APP_SECRET_KEY=collectstatic-build-only \
    JWT_SECRET_KEY=collectstatic-build-only \
    REDIS_URL=redis://127.0.0.1:6379/1 \
    EMAIL_HOST=localhost \
    python manage.py collectstatic --noinput

# Non-root runtime user (uid 1000). Code stays root-owned and read-only; only the
# upload directory (mounted as a volume) is writable
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /app/media \
    && chown app:app /app/media \
    && chown -R app:app /app/static
USER app

EXPOSE 8000

# the slim image has no curl; /health/ready checks the database and Redis.
# Services that don't serve HTTP (celery, beat, migrate) disable it in compose
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=5)"]

# granian unless APP_ENVIRONMENT is exactly "dev", so an unset or mistyped value never
# falls back to runserver. exec: the server gets SIGTERM on docker stop
CMD ["sh", "-c", "if [ \"$APP_ENVIRONMENT\" = 'dev' ]; then exec python manage.py runserver 0.0.0.0:8000; else exec granian --interface wsgi --host 0.0.0.0 --port 8000 --workers 2 --respawn-failed-workers app_core.wsgi:application; fi"]
