from django.apps import AppConfig


class AppReportConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "app_report"
    # admin modules for roles (utils_common/permission_catalogue.py)
    permission_modules = [
        {
            "module": "report_templates",
            "label": "Report templates",
            "actions": {
                "view": "app_report.view_reporttemplate",
            },
        },
        {
            "module": "reports",
            "label": "Reports",
            "actions": {
                "view": "app_report.view_report",
                "edit": "app_report.change_report",
                "sign": "app_report.sign_report",
                "add_addendum": "app_report.add_reportaddendum",
            },
        },
    ]
