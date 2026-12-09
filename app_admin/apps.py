from django.apps import AppConfig


class VqAdminConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "app_admin"
    # user and role admin use app_auth's and auth's permissions; none of its own
