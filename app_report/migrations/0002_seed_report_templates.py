from django.db import migrations

# docs/system-design-low-level.md §1.2: one template per procedure in the MVP
STROKE_TEMPLATE_NAME = "MRI Brain: stroke protocol"
STROKE_TEMPLATE_SECTIONS = [
    {"key": "clinical_information", "title": "Clinical information", "default_text": ""},
    {
        "key": "technique",
        "title": "Technique",
        "default_text": (
            "MRI brain, stroke protocol: AX DWI and ADC, 3D post-contrast, "
            "AX SWAN, AX T1, AX T2 FLAIR, AX T2."
        ),
    },
    {"key": "comparison", "title": "Comparison", "default_text": ""},
    {"key": "findings", "title": "Findings", "default_text": ""},
    {"key": "impression", "title": "Impression", "default_text": ""},
]


def seedTemplates(apps, schema_editor):
    ReportTemplate = apps.get_model("app_report", "ReportTemplate")
    ReportTemplate.objects.get_or_create(
        name=STROKE_TEMPLATE_NAME,
        defaults={
            "procedure": "mri_brain_stroke",  # app_ris.enums.ProcedureEnum
            "sections": STROKE_TEMPLATE_SECTIONS,
            "is_active": True,
        },
    )


def unseedTemplates(apps, schema_editor):
    # PROTECT: fails while reports still point to it (templates are never deleted)
    ReportTemplate = apps.get_model("app_report", "ReportTemplate")
    ReportTemplate.objects.filter(name=STROKE_TEMPLATE_NAME).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("app_report", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(seedTemplates, unseedTemplates),
    ]
