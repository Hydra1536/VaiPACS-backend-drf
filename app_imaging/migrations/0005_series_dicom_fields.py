import pydicom.uid
from django.db import migrations, models
from pydicom.uid import generate_uid


def backfillUids(apps, schema_editor):
    """Existing series (slot placeholders) and studies get a generated DICOM UID."""
    Series = apps.get_model("app_imaging", "Series")
    Study = apps.get_model("app_imaging", "Study")
    for series in Series.objects.filter(series_instance_uid__isnull=True).iterator():
        series.series_instance_uid = generate_uid()
        series.save(update_fields=["series_instance_uid"])
    for study in Study.objects.filter(study_instance_uid__isnull=True).iterator():
        study.study_instance_uid = generate_uid()
        study.save(update_fields=["study_instance_uid"])


class Migration(migrations.Migration):
    """Series are DICOM series (grouped by SeriesInstanceUID); slot is a staff tag."""

    dependencies = [
        ("app_imaging", "0004_series_slot_procedures"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="series",
            name="imaging_series_study_slot_uniq",
        ),
        migrations.AddField(
            model_name="series",
            name="series_instance_uid",
            field=models.CharField(max_length=64, null=True),
        ),
        migrations.AddField(
            model_name="series",
            name="description",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="series",
            name="modality",
            field=models.CharField(blank=True, default="", max_length=16),
        ),
        migrations.AddField(
            model_name="series",
            name="series_number",
            field=models.IntegerField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="series",
            name="slot",
            field=models.CharField(
                blank=True,
                choices=[
                    ("stroke", "stroke"),
                    ("contrast", "contrast"),
                    ("hemorrhage", "hemorrhage"),
                    ("comparison", "comparison"),
                    ("edema", "edema"),
                    ("vessels", "vessels"),
                    ("ax_t1", "ax_t1"),
                    ("ax_t2", "ax_t2"),
                    ("ax_flair", "ax_flair"),
                    ("ax_dwi", "ax_dwi"),
                    ("ax_brain", "ax_brain"),
                    ("ax_bone", "ax_bone"),
                    ("cor_recon", "cor_recon"),
                    ("sag_recon", "sag_recon"),
                    ("pa", "pa"),
                    ("lateral", "lateral"),
                    ("sag_t1", "sag_t1"),
                    ("sag_t2", "sag_t2"),
                    ("sag_stir", "sag_stir"),
                ],
                max_length=20,
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="study",
            name="study_instance_uid",
            field=models.CharField(
                blank=True, default=pydicom.uid.generate_uid, max_length=64, null=True
            ),
        ),
        migrations.RunPython(backfillUids, migrations.RunPython.noop),
    ]
