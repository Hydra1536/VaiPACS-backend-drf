from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("app_ris", "0002_order_ris_number"),
    ]

    operations = [
        migrations.AlterField(
            model_name="order",
            name="ris_number",
            field=models.CharField(max_length=20, unique=True),
        ),
        migrations.AlterField(
            model_name="order",
            name="procedure",
            field=models.CharField(
                choices=[
                    ("mri_brain_stroke", "mri_brain_stroke"),
                    ("mri_brain_routine", "mri_brain_routine"),
                    ("ct_head", "ct_head"),
                    ("xray_chest", "xray_chest"),
                    ("mri_spine", "mri_spine"),
                ],
                default="mri_brain_stroke",
                max_length=40,
            ),
        ),
    ]
