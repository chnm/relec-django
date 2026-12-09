import os
import subprocess
import sys

URL_SCRIPT = """
from django.core.files.storage import default_storage
print(default_storage.url("census_images/originals/a b.jpg"))
"""

CLASS_SCRIPT = """
from django.core.files.storage import storages
cls = type(storages["{alias}"])
print(cls.__module__ + "." + cls.__name__)
"""


def run_with_object_storage(script):
    # Settings are read once at import, so evaluate them in a fresh interpreter.
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "DJANGO_READ_DOT_ENV_FILE": "False",
        "APP_FQDN": "dev.religiousecologies.org",
        "OBJ_STORAGE": "True",
        "OBJ_STORAGE_ACCESS_KEY_ID": "GKtest",
        "OBJ_STORAGE_SECRET_ACCESS_KEY": "secret",
        "OBJ_STORAGE_BUCKET_NAME": "religiousecologies.org",
        "OBJ_STORAGE_ENDPOINT_URL": "http://obj.rrchnm.internal:3900",
        "OBJ_STORAGE_REGION": "rrchnm",
    }
    return subprocess.run(
        [sys.executable, "-c", "import django\ndjango.setup()\n" + script],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_object_storage_media_urls_are_unsigned_and_same_origin():
    assert run_with_object_storage(URL_SCRIPT) == (
        "https://dev.religiousecologies.org/media/census_images/originals/a%20b.jpg"
    )


def test_default_media_storage_keeps_the_stock_class_path():
    # easy-thumbnails keys every cached thumbnail row by the md5 of this dotted
    # path, so a renamed or subclassed default storage hides every thumbnail.
    assert (
        run_with_object_storage(CLASS_SCRIPT.format(alias="default"))
        == "storages.backends.s3.S3Storage"
    )


def test_bulk_downloads_get_the_gzip_aware_storage():
    assert (
        run_with_object_storage(CLASS_SCRIPT.format(alias="downloads"))
        == "config.storage.MediaStorage"
    )
