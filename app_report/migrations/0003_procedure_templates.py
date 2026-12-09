from django.db import migrations, models

# one template per seeded procedure (docs/system-design-low-level.md §1.2); names
# are frozen "<PROCEDURE_LABELS label> report": migrations never import app code
TEMPLATES = {
    "mri_brain_routine": (
        "MRI Brain: routine report",
        "MRI brain, routine: AX T1, AX T2, AX T2 FLAIR, AX DWI and ADC.",
    ),
    "ct_head": (
        "CT Head report",
        "Non-contrast CT head: axial brain and bone windows, coronal and sagittal "
        "reconstructions.",
    ),
    "xray_chest": ("Chest X-ray report", "Chest radiograph: PA and lateral views."),
    "mri_spine": ("MRI Spine report", "MRI spine: SAG T1, SAG T2, SAG STIR, AX T2."),
}


def getSections(technique):
    return [
        {
            "key": "clinical_information",
            "title": "Clinical information",
            "default_text": "",
        },
        {"key": "technique", "title": "Technique", "default_text": technique},
        {"key": "comparison", "title": "Comparison", "default_text": ""},
        {"key": "findings", "title": "Findings", "default_text": ""},
        {"key": "impression", "title": "Impression", "default_text": ""},
    ]


def seedTemplates(apps, schema_editor):
    ReportTemplate = apps.get_model("app_report", "ReportTemplate")
    for procedure, (name, technique) in TEMPLATES.items():
        ReportTemplate.objects.get_or_create(
            name=name,
            defaults={
                "procedure": procedure,
                "sections": getSections(technique),
                "is_active": True,
            },
        )


def unseedTemplates(apps, schema_editor):
    # PROTECT: fails while reports still point to them (templates are never deleted)
    ReportTemplate = apps.get_model("app_report", "ReportTemplate")
    names = [name for name, _ in TEMPLATES.values()]
    ReportTemplate.objects.filter(name__in=names).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("app_report", "0002_seed_report_templates"),
    ]

    operations = [
        migrations.AlterField(
            model_name="reporttemplate",
            name="procedure",
            field=models.CharField(
                choices=[
                    ("mri_brain_stroke", "mri_brain_stroke"),
                    ("mri_brain_routine", "mri_brain_routine"),
                    ("ct_head", "ct_head"),
                    ("xray_chest", "xray_chest"),
                    ("mri_spine", "mri_spine"),
                ],
                max_length=40,
            ),
        ),
        migrations.RunPython(seedTemplates, unseedTemplates),
    ]
