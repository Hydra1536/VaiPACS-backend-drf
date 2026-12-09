from django.apps import AppConfig


class AppImagingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "app_imaging"
    # admin modules for roles (utils_common/permission_catalogue.py)
    permission_modules = [
        {
            "module": "images",
            "label": "Images",
            "actions": {
                "view": "app_imaging.view_instance",
                "delete": "app_imaging.delete_instance",
                "import": "app_imaging.import_images",
            },
        },
        {
            "module": "unmatched",
            "label": "Mismatch worklist",
            "actions": {
                "view": "app_imaging.view_unmatchedstudy",
                "attach": "app_imaging.attach_unmatchedstudy",
                "delete": "app_imaging.delete_unmatchedstudy",
            },
        },
        {
            "module": "studies",
            "label": "Studies",
            "actions": {
                "edit": "app_imaging.change_study",
                "set_comparison": "app_imaging.set_comparison_study",
            },
        },
        {
            "module": "annotations",
            "label": "Annotations",
            "actions": {
                "view": "app_imaging.view_annotation",
                "create": "app_imaging.add_annotation",
                "edit": "app_imaging.change_annotation",
                "delete": "app_imaging.delete_annotation",
            },
        },
    ]

    def ready(self):
        import pydicom.config

        # header values are PHI: pydicom's validation warnings would quote them in logs
        pydicom.config.settings.reading_validation_mode = pydicom.config.IGNORE

        # imaging -> ris only: app_ris never imports app_imaging
        from app_imaging.utils import onOrderCreated
        from app_ris.signals import order_created

        order_created.connect(onOrderCreated, dispatch_uid="app_imaging.order_created")
