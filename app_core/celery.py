from __future__ import absolute_import, unicode_literals
import logging
import os
from celery import Celery

logger = logging.getLogger(__name__)

# Set the default Django settings module for the 'celery' program.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "app_core.settings")

app = Celery("app_core")

# Using a string here means the worker doesn't have to serialize
# the configuration object to child processes.
# Namespace 'CELERY' means all celery-related configs should start with 'CELERY_'.
app.config_from_object("django.conf:settings", namespace="CELERY")

# Automatically discover tasks from all registered apps.
app.autodiscover_tasks()

# Load celery beat schedules
app.conf.beat_scheduler = "django_celery_beat.schedulers.DatabaseScheduler"


@app.task(bind=True)
def debug_task(self):
    logger.info("Request: %r", self.request)
