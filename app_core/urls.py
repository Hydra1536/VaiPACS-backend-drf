"""
URL configuration for app_core project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.2/topics/http/urls/
Each app is mounted under its own prefix and namespace.
"""

from django.contrib import admin
from django.urls import URLPattern, URLResolver, path, include
from django.conf.urls.static import static
from django.conf import settings
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)


# JSON instead of Django's HTML pages (only used when DEBUG is off)
handler404 = "utils_common.exception_handler.jsonNotFoundView"
handler500 = "utils_common.exception_handler.jsonServerErrorView"

urlpatterns: list[URLPattern | URLResolver] = [
    path("admin/", admin.site.urls),
    path("auth/", include(("app_auth.urls", "app_auth"), namespace="app_auth")),
    path("app-admin/", include(("app_admin.urls", "app_admin"), namespace="app_admin")),
    path("audit/", include(("app_audit.urls", "app_audit"), namespace="app_audit")),
    path("ris/", include(("app_ris.urls", "app_ris"), namespace="app_ris")),
    path(
        "imaging/",
        include(("app_imaging.urls", "app_imaging"), namespace="app_imaging"),
    ),
    path(
        "reports/", include(("app_report.urls", "app_report"), namespace="app_report")
    ),
    path(
        "exchange/",
        include(("app_exchange.urls", "app_exchange"), namespace="app_exchange"),
    ),
    path(
        "receiver/",
        include(("app_receiver.urls", "app_receiver"), namespace="app_receiver"),
    ),
]

if settings.DEBUG:
    urlpatterns += [
        # OpenAPI 3 schema (YAML; ?format=json for JSON) and its UIs
        path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
        path(
            "api/docs/",
            SpectacularSwaggerView.as_view(url_name="schema"),
            name="schema-swagger-ui",
        ),
        path(
            "api/redoc/",
            SpectacularRedocView.as_view(url_name="schema"),
            name="schema-redoc",
        ),
    ]
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)  # type: ignore[arg-type]
