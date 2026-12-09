import logging
import traceback

from django.conf import settings
from django.http import JsonResponse
from rest_framework import status

from utils_common.exception_handler import SERVER_ERROR_MSG
from utils_common.response_utils import getErrorBody

logger = logging.getLogger(__name__)
# innermost frames, where the error was raised
MAX_LOGGED_FRAMES = 15


class GlobalExceptionHandlerMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        return response

    def process_exception(self, request, exception):
        # Django won't log it because this returns a response, so log it here. Only the
        # class and the frames: the message (e.g. a DB error's row values) can hold PHI.
        # In DEBUG (local dev, synthetic data only) the message too, to debug it
        error_class = type(exception)
        frames = traceback.extract_tb(exception.__traceback__)[-MAX_LOGGED_FRAMES:]
        logger.error(
            "Unhandled error on %s %s: %s.%s%s at %s",
            request.method,
            request.path,
            error_class.__module__,
            error_class.__qualname__,
            f" ({exception})" if settings.DEBUG else "",
            " > ".join(f"{f.filename}:{f.lineno}:{f.name}" for f in frames),
        )

        # Return a JsonResponse instead of a DRF Response
        return JsonResponse(
            getErrorBody(SERVER_ERROR_MSG, "server_error"),
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
