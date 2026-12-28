from pathlib import PurePath
from uuid import uuid4

from botocore.config import Config
from django.core.files.storage import FileSystemStorage
from storages.backends.s3 import S3Storage


class DurableMediaStorage(S3Storage):
    """Use private S3 for reads and keep the same object names on the rollback disk."""

    def __init__(self, **settings):
        super().__init__(
            client_config=Config(
                connect_timeout=3,
                read_timeout=10,
                retries={"mode": "standard", "total_max_attempts": 3},
            ),
            **settings,
        )
        self.local = FileSystemStorage()

    def generate_filename(self, filename):
        path = PurePath(super().generate_filename(filename))
        # Independent uploads with the same original name must never share an S3 key.
        return path.with_name(f"{uuid4().hex}{path.suffix}").as_posix()

    def _save(self, name, content):
        name = super()._save(name, content)
        content.seek(0)
        if self.local.save(name, content) != name:
            raise OSError("Rollback media copy has a different name")
        return name
