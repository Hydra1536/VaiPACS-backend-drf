from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from app_imaging.synthetic import (
    LESION_CHOICES,
    SLOTS,
    buildStudy,
    corrupt,
    datasetToBytes,
    loadBrainModel,
)
from utils_common.seed_utils import assertSeedAllowed

BRAINWEB_CITATION = (
    "Anatomy: BrainWeb simulated brain (Cocosco et al., NeuroImage 5(4) S425, 1997; "
    "Collins et al., IEEE TMI 17(3) 463-468, 1998; Kwan et al., IEEE TMI 18(11) "
    "1085-97, 1999; Aubert-Broche et al., NeuroImage 32(1) 138-145, 2006)."
)
# flag -> synthetic.corrupt() kind; each writes one file into <out>/_rejects/
REJECT_FLAGS = {
    "burned_in": "burned_in",
    "monochrome1": "monochrome1",
    "multi_frame": "multi_frame",
    "jpeg2000": "jpeg2000_syntax",
    "wrong_patient": "wrong_patient",
}


class Command(BaseCommand):
    help = (
        "Demo seed (APP_DEBUG=True or ALLOW_DEMO_SEED=true): write one synthetic brain MRI study as DICOM, "
        "one folder per series slot (stroke, contrast, hemorrhage, comparison, edema, "
        "vessels) of IM0001.dcm..., plus optional reject-test files in _rejects/. "
        "Synthetic data only. " + BRAINWEB_CITATION
    )

    def add_arguments(self, parser):
        parser.add_argument("--out", required=True, help="Empty or new folder")
        parser.add_argument("--patient-id", default="SYN0001")
        parser.add_argument("--patient-name", default="SYNTHETIC^DEMO")
        parser.add_argument("--slices", type=int, default=12, help="1-64 per stack")
        parser.add_argument("--seed", type=int, default=0)
        parser.add_argument("--lesion", choices=LESION_CHOICES, default="auto")
        for flag in REJECT_FLAGS:
            parser.add_argument(f"--{flag.replace('_', '-')}", action="store_true")

    def handle(self, *args, **options):
        assertSeedAllowed("make_synthetic_dicom")
        if not 1 <= options["slices"] <= 64:
            raise CommandError("--slices must be 1-64.")
        out = Path(options["out"])
        if out.exists() and any(out.iterdir()):
            raise CommandError(f"{out} is not empty; pick a new folder.")

        # no runtime download outside dev: a missing model means the phantom
        model = loadBrainModel(
            settings.DEMO_MODEL_CACHE_DIR or None, allow_download=settings.DEBUG
        )
        self.stdout.write(f"Anatomy source: {model.source}")
        study = buildStudy(
            model,
            patient_id=options["patient_id"],
            patient_name=options["patient_name"],
            patient_birth_date="19700101",
            patient_sex="O",
            accession_number="SYN-ACC-0001",
            study_date=timezone.localdate(),
            seed=options["seed"],
            slices=options["slices"],
            lesion=options["lesion"],
        )
        for slot in SLOTS:
            folder = out / slot
            folder.mkdir(parents=True)
            for ds in study[slot]:
                (folder / f"IM{ds.InstanceNumber:04d}.dcm").write_bytes(
                    datasetToBytes(ds)
                )
            self.stdout.write(f"  {folder}  {len(study[slot])} files")

        kinds = [kind for flag, kind in REJECT_FLAGS.items() if options[flag]]
        if kinds:
            folder = out / "_rejects"
            folder.mkdir()
            for kind in kinds:
                (folder / f"{kind}.dcm").write_bytes(
                    datasetToBytes(corrupt(study["stroke"][0], kind))
                )
            self.stdout.write(f"  {folder}  {len(kinds)} files ({', '.join(kinds)})")
        self.stdout.write(self.style.SUCCESS(f"Synthetic study written to {out}"))
