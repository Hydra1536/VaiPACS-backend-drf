"""Health endpoints for Docker and uptime monitors (readme.md, "Health checks").

Middleware placed first in MIDDLEWARE: it answers before ALLOWED_HOSTS, the SSL
redirect, auth and throttling, so a probe to http://127.0.0.1:8000 works. Not part
of the OpenAPI contract.
"""

import logging

from django.core.cache import cache
from django.db import connection
from django.http import JsonResponse
from rest_framework import status

from utils_common.response_utils import getSuccessBody

logger = logging.getLogger(__name__)

LIVE_PATH = "/health/live"
READY_PATH = "/health/ready"
CACHE_KEY = "health_check"
OK = "ok"
FAIL = "fail"


def checkDatabase() -> bool:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        return True
    except Exception:
        logger.exception("Health check: database unavailable")
        return False


def checkCache() -> bool:
    try:
        cache.set(CACHE_KEY, OK, timeout=10)
        return cache.get(CACHE_KEY) == OK
    except Exception:
        logger.exception("Health check: cache unavailable")
        return False


def getReadyResponse():
    checks = {"database": checkDatabase(), "cache": checkCache()}
    data = {name: OK if passed else FAIL for name, passed in checks.items()}
    if all(checks.values()):
        return JsonResponse(getSuccessBody("OK", data))
    # error details stay in the logs, never in the body
    body = {"msg": "Service unavailable", "code": "service_unavailable", "data": data}
    return JsonResponse(body, status=status.HTTP_503_SERVICE_UNAVAILABLE)


class HealthCheckMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method == "GET":
            if request.path == LIVE_PATH:
                return JsonResponse(getSuccessBody("OK", {"status": OK}))
            if request.path == READY_PATH:
                return getReadyResponse()
        return self.get_response(request)
