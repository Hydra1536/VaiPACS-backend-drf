from django.apps import AppConfig


class AppExchangeConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "app_exchange"
    # admin modules for roles (utils_common/permission_catalogue.py)
    permission_modules = [
        {
            "module": "export_selection",
            "label": "Export selection",
            "actions": {
                "view": "app_exchange.view_exportselection",
                "edit": "app_exchange.change_exportselection",
            },
        },
        {
            "module": "dispatch",
            "label": "Send to external system",
            "actions": {
                "view": "app_exchange.view_dispatch",
                "create": "app_exchange.add_dispatch",
            },
        },
    ]

    def ready(self):
        from app_exchange import checks  # noqa: F401  registers the system checks
