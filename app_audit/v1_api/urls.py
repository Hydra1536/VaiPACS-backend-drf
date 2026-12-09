from django.urls import path

from app_audit.v1_api.views.audit_admin_views import (
    AuditActionListView,
    AuditLogListView,
    AuditPurgePreviewView,
    AuditPurgeView,
)

app_name = "v1"
urlpatterns = [
    path("admin/logs", AuditLogListView.as_view(), name="admin-log-list"),
    path("admin/actions", AuditActionListView.as_view(), name="admin-action-list"),
    path(
        "admin/logs/purge-preview",
        AuditPurgePreviewView.as_view(),
        name="admin-log-purge-preview",
    ),
    path("admin/logs/purge", AuditPurgeView.as_view(), name="admin-log-purge"),
]
