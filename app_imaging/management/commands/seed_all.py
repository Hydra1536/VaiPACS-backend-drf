from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from app_imaging.management.commands.make_test_bundles import ensureTestBundleOrders
from app_ris.management.commands.seed_demo import STAFF
from utils_common.seed_utils import assertSeedAllowed


class Command(BaseCommand):
    help = (
        "Demo seed in one run (APP_DEBUG=True or ALLOW_DEMO_SEED=true): clinical "
        "roles, the 5 demo staff, synthetic patients and orders (seed_demo), synthetic "
        "MRI studies processed in-process, no Celery worker needed "
        "(seed_demo_studies), then annotations, reports and export selections "
        "(seed_demo_reading), and the two reserved test-bundle orders "
        "(make_test_bundles). Idempotent; never deletes anything. With APP_DEBUG off "
        "the staff password comes from DEMO_SEED_PASSWORD or --password."
    )

    def add_arguments(self, parser):
        parser.add_argument("--slices", type=int, default=8, help="1-64 per stack")
        parser.add_argument(
            "--no-studies", action="store_true", help="Staff, patients and orders only"
        )
        parser.add_argument(
            "--no-reading",
            action="store_true",
            help="No annotations, reports or export selections",
        )
        parser.add_argument(
            "--password",
            help="Staff password (APP_DEBUG off: else DEMO_SEED_PASSWORD; required).",
        )
        parser.add_argument(
            "--reset-passwords",
            action="store_true",
            help="APP_DEBUG off: also set the password of staff that already exist.",
        )

    def handle(self, *args, **options):
        assertSeedAllowed("seed_all")
        if not 1 <= options["slices"] <= 64:  # before seed_demo writes anything
            raise CommandError("--slices must be 1-64.")
        call_command(
            "seed_demo",
            with_studies=not options["no_studies"],
            slices=options["slices"],
            no_reading=options["no_reading"],
            password=options["password"],
            reset_passwords=options["reset_passwords"],
            stdout=self.stdout,
        )
        # after seed_demo, by its users; not inside seed_demo, so its counts stay
        orders = ensureTestBundleOrders()
        accessions = ", ".join(order.accession_number for order in orders)
        self.stdout.write(f"Test bundle orders (make_test_bundles): {accessions}.")
        # seed_demo sets the dev default in dev when no --password is given
        if settings.DEBUG and not options["password"]:
            heading = "seed_all done. Demo logins (password Vaipacs@123):"
        else:
            heading = "seed_all done. Demo logins (password not shown):"
        self.stdout.write(self.style.SUCCESS(f"\n{heading}"))
        for email, _, _, role in STAFF:
            self.stdout.write(f"  {email:<12} {role}")
