from django.db import migrations

# frozen copy of SeriesSlotEnum order: migrations never import app code
SLOTS = ["stroke", "contrast", "hemorrhage", "comparison", "edema", "vessels"]


def backfillStudies(apps, schema_editor):
    """A study + its 6 series for every order placed before app_imaging existed."""
    Order = apps.get_model("app_ris", "Order")
    Study = apps.get_model("app_imaging", "Study")
    Series = apps.get_model("app_imaging", "Series")
    for order in Order.objects.filter(study__isnull=True).iterator():
        study = Study.objects.create(order=order)
        Series.objects.bulk_create(
            [
                Series(study=study, slot=slot, display_order=position)
                for position, slot in enumerate(SLOTS, start=1)
            ]
        )


def removeEmptyStudies(apps, schema_editor):
    """Reverse: drop only studies that hold nothing (no image, no comparison link)."""
    Study = apps.get_model("app_imaging", "Study")
    Series = apps.get_model("app_imaging", "Series")
    linked = Study.objects.filter(comparison_study__isnull=False).values(
        "comparison_study_id"
    )
    empty = Study.objects.filter(
        instances__isnull=True, comparison_study__isnull=True
    ).exclude(pk__in=linked)
    empty_ids = list(empty.values_list("pk", flat=True))
    Series.objects.filter(study_id__in=empty_ids).delete()
    Study.objects.filter(pk__in=empty_ids).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("app_imaging", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(backfillStudies, removeEmptyStudies),
    ]
