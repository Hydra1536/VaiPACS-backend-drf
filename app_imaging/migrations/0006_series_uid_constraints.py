from django.db import migrations, models


class Migration(migrations.Migration):
    """After the 0005 backfill (separate transaction: no pending trigger events)."""

    dependencies = [
        ("app_imaging", "0005_series_dicom_fields"),
    ]

    operations = [
        migrations.AlterField(
            model_name="series",
            name="series_instance_uid",
            field=models.CharField(max_length=64),
        ),
        migrations.AddConstraint(
            model_name="series",
            constraint=models.UniqueConstraint(
                fields=("study", "series_instance_uid"),
                name="imaging_series_study_uid_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="series",
            constraint=models.UniqueConstraint(
                condition=models.Q(("slot__isnull", False)),
                fields=("study", "slot"),
                name="imaging_series_study_slot_uniq",
            ),
        ),
    ]
