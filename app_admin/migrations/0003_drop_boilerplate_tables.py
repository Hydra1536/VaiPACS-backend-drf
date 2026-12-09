# Hand-written (2026-12-03): the boilerplate apps app_blog, app_support and
# public_api were deleted from the code (owner decision), so their own migrations
# can't drop their tables any more. Their data was demo-only and is not kept.

from django.db import migrations

DROPPED_APPS = ("app_blog", "app_support")
# children first (blogpost references blogmedia and blogcategory)
DROPPED_TABLES = (
    "app_blog_blogpost",
    "app_blog_blogmedia",
    "app_blog_blogcategory",
    "app_support_supportinfo",
    "app_support_contactus",
)


def deleteStaleContentTypes(apps, schema_editor):
    """Their content types; the cascade removes the permissions from every role."""
    ContentType = apps.get_model("contenttypes", "ContentType")
    ContentType.objects.filter(app_label__in=DROPPED_APPS).delete()
    # the dashboard-summary permission's holder model (0002)
    ContentType.objects.filter(app_label="app_admin", model="adminpermission").delete()


class Migration(migrations.Migration):
    dependencies = [
        ("app_admin", "0002_remove_dashboard_permission"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("admin", "0003_logentry_add_action_flag_choices"),
    ]

    operations = [
        migrations.RunSQL(
            [f"DROP TABLE IF EXISTS {table}" for table in DROPPED_TABLES],
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.RunSQL(
            "DELETE FROM django_migrations "
            "WHERE app IN ('app_blog', 'app_support', 'public_api')",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.RunPython(
            deleteStaleContentTypes, reverse_code=migrations.RunPython.noop
        ),
    ]
