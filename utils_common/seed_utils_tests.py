"""assertSeedAllowed: the shared guard of the demo seed commands."""

import pytest
from django.core.management import CommandError, call_command

from utils_common.seed_utils import assertSeedAllowed


def test_refuses_with_debug_and_allow_off_naming_command_and_both_variables(settings):
    settings.DEBUG = False
    settings.ALLOW_DEMO_SEED = False

    with pytest.raises(CommandError) as error:
        assertSeedAllowed("seed_xyz")

    message = str(error.value)
    assert "seed_xyz" in message
    assert "APP_DEBUG" in message and "ALLOW_DEMO_SEED" in message


def test_passes_with_debug_on(settings):
    settings.DEBUG = True
    settings.ALLOW_DEMO_SEED = False

    assertSeedAllowed("seed_xyz")


def test_passes_with_allow_demo_seed_on_and_debug_off(settings):
    settings.DEBUG = False
    settings.ALLOW_DEMO_SEED = True

    assertSeedAllowed("seed_xyz")


@pytest.mark.django_db
def test_reset_demo_data_still_refuses_with_debug_off_and_allow_on(settings):
    settings.DEBUG = False
    settings.ALLOW_DEMO_SEED = True

    with pytest.raises(CommandError, match="APP_DEBUG=True"):
        call_command("reset_demo_data", "--yes")
