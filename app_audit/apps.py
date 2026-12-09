from django.apps import AppConfig


class AppAuditConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "app_audit"
    # admin modules for roles (utils_common/permission_catalogue.py)
    permission_modules = [
        {
            "module": "audit_log",
            "label": "Audit log",
            "actions": {
                "view": "app_audit.view_auditlog",
                "delete": "app_audit.delete_auditlog",
            },
        },
    ]
