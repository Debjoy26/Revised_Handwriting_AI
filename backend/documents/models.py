import uuid

from django.contrib.auth.models import User
from django.db import models


def doc_upload_to(instance: "Document", filename: str) -> str:
    return f"originals/{instance.id}/{filename}"


class Document(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="documents")
    filename = models.CharField(max_length=255)
    kind = models.CharField(max_length=16, choices=[("pdf", "pdf"), ("images", "images")])
    status = models.CharField(max_length=16, default="processing")
    error = models.TextField(blank=True, default="")
    created = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.filename} [{self.status}]"


class Page(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="pages")
    page_no = models.PositiveIntegerField()
    image = models.FileField(upload_to="pages/")
    raw_text = models.TextField(blank=True, default="")
    edited_text = models.TextField(blank=True, default="")
    status = models.CharField(max_length=16, default="queued")

    class Meta:
        ordering = ["page_no"]
        unique_together = [("document", "page_no")]
