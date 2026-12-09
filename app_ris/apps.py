from django.apps import AppConfig


class AppRisConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "app_ris"
    # admin modules for roles (utils_common/permission_catalogue.py)
    permission_modules = [
        {
            "module": "patients",
            "label": "Patients",
            "actions": {
                "view": "app_ris.view_patient",
                "create": "app_ris.add_patient",
                "edit": "app_ris.change_patient",
            },
        },
        {
            "module": "orders",
            "label": "Orders",
            "actions": {
                "view": "app_ris.view_order",
                "create": "app_ris.add_order",
                "edit": "app_ris.change_order",
                "assign": "app_ris.assign_order",
            },
        },
    ]
