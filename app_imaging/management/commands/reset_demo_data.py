import shutil
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory
from app_audit.utils import recordAudit
from app_exchange.models import (
    Dispatch,
    ExportSelection,
    PseudonymMap,
    StudyExportIdentity,
)
from app_imaging.models import (
    Annotation,
    Instance,
    Series,
    Study,
    UnmatchedInstance,
    UnmatchedStudy,
)
from app_receiver.models import ReceiverMessage
from app_report.models import Report, ReportAddendum
from app_ris.models import AccessionCounter, Order, Patient, RisNumberCounter

MEDIA_DIRS = ("studies", "unmatched")  # the stored DICOM files and thumbnails


class Command(BaseCommand):
    help = (
        "Dev only (APP_DEBUG=True, needs --yes): delete every clinical row - "
        "dispatches, export selections, receiver messages, reports, annotations, "
        "images, studies, Mismatch rows, orders, patients and the RIS counters - "
        "and the media/studies and media/unmatched folders. Users, roles, report "
        "templates and the audit log stay. Then seed again (seed_demo)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--yes", action="store_true", help="Confirm: this deletes data"
        )

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("reset_demo_data only runs with APP_DEBUG=True.")
        if not options["yes"]:
            raise CommandError("This deletes every patient and image: add --yes.")

        counts = {}
        with transaction.atomic():
            # children before parents: most links are PROTECT
            for label, queryset in (
                ("dispatches", Dispatch.objects.all()),  # + HL7 messages, links
                ("export_selections", ExportSelection.objects.all()),
                ("export_identities", StudyExportIdentity.objects.all()),
                ("pseudonyms", PseudonymMap.objects.all()),
                ("receiver_messages", ReceiverMessage.objects.all()),
                ("report_addenda", ReportAddendum.objects.all()),
                ("reports", Report.objects.all()),
                ("annotations", Annotation.objects.all()),
                ("instances", Instance.objects.all()),
                ("series", Series.objects.all()),
            ):
                counts[label] = queryset.delete()[0]
            Study.objects.update(comparison_study=None)  # a self link is PROTECT
            for label, queryset in (
                ("studies", Study.objects.all()),
                ("unmatched_instances", UnmatchedInstance.objects.all()),
                ("unmatched_studies", UnmatchedStudy.objects.all()),
                ("orders", Order.objects.all()),
                ("patients", Patient.objects.all()),
                ("accession_counters", AccessionCounter.objects.all()),
                ("ris_counters", RisNumberCounter.objects.all()),
            ):
                counts[label] = queryset.delete()[0]
            # counts only: no identifier of a deleted row
            recordAudit(
                None,
                audit_actions.DEMO_DATA_RESET,
                category=AuditCategory.WRITE,
                changes=counts,
            )
            # files go only once the rows are gone for good
            transaction.on_commit(self.removeMediaDirs)

        for label, count in counts.items():
            self.stdout.write(f"  {label:<20}{count:>7}")
        self.stdout.write(
            self.style.SUCCESS(
                "Demo data reset. Seed again: python manage.py seed_all"
            )
        )

    def removeMediaDirs(self):
        for name in MEDIA_DIRS:
            folder = Path(settings.MEDIA_ROOT) / name
            if folder.is_dir():
                shutil.rmtree(folder)
                self.stdout.write(f"Removed {folder}")
