from django.apps import AppConfig


class VqAuthConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "app_auth"
    # admin modules for roles (utils_common/permission_catalogue.py)
    permission_modules = [
        {
            "module": "users",
            "label": "Users",
            "actions": {
                "view": "app_auth.view_user",
                "create": "app_auth.add_user",
                "delete": "app_auth.delete_user",
            },
        },
        {
            "module": "roles",
            "label": "Roles",
            "actions": {
                "view": "auth.view_group",
                "create": "auth.add_group",
                "edit": "auth.change_group",
                "delete": "auth.delete_group",
                "assign": "app_auth.assign_role",
            },
        },
    ]
