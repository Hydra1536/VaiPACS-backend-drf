import logging

import pydicom
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand

from app_imaging.enums import InstanceStatusEnum
from app_imaging.models import Instance
from services.imaging_services import readInstanceGeometry

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Fill image position, orientation and frame of reference UID of ready, "
        "non-deleted images that have none, from their stored DICOM header. Safe "
        "to run again: images with no geometry in the header stay empty. "
        "--dry-run counts without writing."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="Count only; write nothing"
        )

    def handle(self, *args, **options):
        counts = {"updated": 0, "no_geometry": 0, "failed": 0}
        pending = Instance.objects.filter(
            status=InstanceStatusEnum.READY.value,
            deleted_at__isnull=True,
            image_position_patient__isnull=True,
            image_orientation_patient__isnull=True,
            frame_of_reference_uid__isnull=True,
        ).values_list("pk", "dicom_key")
        for pk, dicom_key in pending.iterator(chunk_size=500):
            try:
                with default_storage.open(dicom_key, "rb") as stored:
                    dataset = pydicom.dcmread(stored, stop_before_pixels=True)
                geometry = readInstanceGeometry(dataset)
            except Exception:  # missing or unreadable file: count it, go on
                counts["failed"] += 1
                logger.warning("backfill_instance_geometry failed: instance=%s", pk)
                continue
            if not any(geometry.values()):
                counts["no_geometry"] += 1
                continue
            if not options["dry_run"]:
                Instance.objects.filter(pk=pk).update(**geometry)
            counts["updated"] += 1

        self.stdout.write(
            f"updated {counts['updated']} / no_geometry {counts['no_geometry']} "
            f"/ failed {counts['failed']}"
            + (" (dry run: nothing written)" if options["dry_run"] else "")
        )
