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
    prep = models.JSONField(default=dict, blank=True)
    # Stale-result guard (web JobTicket): prep_rev bumps on every prep change;
    # ocr_rev records which revision was last processed. A result is stored
    # only if the revision is still current.
    prep_rev = models.PositiveIntegerField(default=0)
    ocr_rev = models.IntegerField(default=-1)
    # Ground truth for evaluation (typed by the user, never auto-filled).
    expected_text = models.TextField(blank=True, default="")
    # True only when the user actually typed (programmatic raw copies don't count).
    edited_dirty = models.BooleanField(default=False)
    # Slot-claim timestamp (auto_now): a "processing" claim older than the
    # lease is treated as crashed and may be stolen by another run.
    updated_at = models.DateTimeField(auto_now=True)
    # Region review (desktop parity): [{polygon:[[x,y]x4], box:[x0,y0,x1,y1],
    # text, detScore, recScore}] in working-image pixels. Raw text stays source of truth.
    regions = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["page_no"]
        unique_together = [("document", "page_no")]
