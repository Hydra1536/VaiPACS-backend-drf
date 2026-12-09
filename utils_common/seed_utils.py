from django.conf import settings
from django.core.management.base import CommandError


def assertSeedAllowed(command_name):
    """Demo seed commands run in dev (APP_DEBUG on), or in a demo/staging deployment
    that opts in with ALLOW_DEMO_SEED. Never used by reset_demo_data (dev only)."""
    if not (settings.DEBUG or settings.ALLOW_DEMO_SEED):
        raise CommandError(
            f"{command_name} only runs with APP_DEBUG=True or ALLOW_DEMO_SEED=true."
        )
