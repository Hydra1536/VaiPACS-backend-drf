from django.apps import AppConfig


class AppReceiverConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "app_receiver"
    # admin modules for roles (utils_common/permission_catalogue.py)
    permission_modules = [
        {
            "module": "receiver",
            "label": "Demo receiver",
            "actions": {
                "view": "app_receiver.view_receivermessage",
            },
        },
    ]
