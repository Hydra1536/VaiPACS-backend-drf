import pytest

from app_ris.test_utils import makePatient, makeStaff


@pytest.fixture(autouse=True)
def isolated_media(settings, tmp_path):
    """Every imaging test writes to its own temp dir, never backend/media."""
    settings.MEDIA_ROOT = str(tmp_path / "media")


@pytest.fixture
def tech(db):
    return makeStaff("Technologist")


@pytest.fixture
def radiologist(db):
    return makeStaff("Radiologist")


@pytest.fixture
def desk(db):
    return makeStaff("Front desk")


@pytest.fixture
def admin_staff(db):
    return makeStaff("Admin")


@pytest.fixture
def patient(tech):
    return makePatient(tech[0])
