import os
import subprocess
import sys

from django.conf import settings
from django.core.files.storage import FileSystemStorage, default_storage

S3_BACKEND = "storages.backends.s3boto3.S3Boto3Storage"


def readDefaultStorageBackend(storage_mode):
    # settings are read once at import, so load them fresh in a child process
    env = {**os.environ, "APP_FILE_STORAGE_MODE": storage_mode}
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from app_core import settings; "
            "print(settings.STORAGES['default']['BACKEND'])",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip().splitlines()[-1]


def test_default_storage_is_local_disk():
    assert "DEFAULT_FILE_STORAGE" not in dir(settings)
    assert isinstance(default_storage, FileSystemStorage)


def test_aws_mode_uses_s3_storage():
    assert readDefaultStorageBackend("aws") == S3_BACKEND


def test_local_mode_uses_file_system_storage():
    assert (
        readDefaultStorageBackend("local")
        == "django.core.files.storage.FileSystemStorage"
    )
