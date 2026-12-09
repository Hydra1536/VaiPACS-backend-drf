import uuid

from django.db import migrations, models

RIS_COUNTER_NAME = "ris"  # frozen copy of app_ris.utils.RIS_COUNTER_NAME


def backfillRisNumbers(apps, schema_editor):
    """RIS-000001.. for existing orders, oldest first; the counter continues after."""
    Order = apps.get_model("app_ris", "Order")
    RisNumberCounter = apps.get_model("app_ris", "RisNumberCounter")
    orders = list(Order.objects.order_by("created_at", "id"))
    for number, order in enumerate(orders, start=1):
        order.ris_number = f"RIS-{number:06d}"
    Order.objects.bulk_update(orders, ["ris_number"], batch_size=500)
    RisNumberCounter.objects.update_or_create(
        name=RIS_COUNTER_NAME, defaults={"last_value": len(orders)}
    )


class Migration(migrations.Migration):
    dependencies = [
        ("app_ris", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="RisNumberCounter",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("name", models.CharField(max_length=20, unique=True)),
                ("last_value", models.PositiveIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
        ),
        migrations.AddField(
            model_name="order",
            name="ris_number",
            field=models.CharField(max_length=20, null=True),
        ),
        # reverse: nothing to undo, the column is dropped by the AddField reverse
        migrations.RunPython(backfillRisNumbers, migrations.RunPython.noop),
    ]
