from django.db import migrations, models


class Migration(migrations.Migration):
    """Series.slot accepts every procedure's slot keys (app_imaging.enums.PROCEDURE_SERIES)."""

    dependencies = [
        ("app_imaging", "0003_annotation"),
    ]

    operations = [
        migrations.AlterField(
            model_name="series",
            name="slot",
            field=models.CharField(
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
            ),
        ),
    ]
