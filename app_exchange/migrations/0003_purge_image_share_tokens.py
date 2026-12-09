from django.db import migrations


def purgeImageShareTokens(apps, schema_editor):
    # the old per-image PNG links can't become one-per-dispatch links (0004);
    # they expire within SHARE_TOKEN_TTL_HOURS anyway. Dispatches and audit rows stay.
    apps.get_model("app_exchange", "ShareToken").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("app_exchange", "0002_dispatch"),
    ]

    operations = [
        migrations.RunPython(purgeImageShareTokens, migrations.RunPython.noop),
    ]
