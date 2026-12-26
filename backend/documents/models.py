import uuid

from django.contrib.auth.models import User
from django.db import models


def doc_upload_to(instance: "Document", filename: str) -> str:
    return f"originals/{instance.id}/{filename}"


def pdf_upload_to(instance: "Document", filename: str) -> str:
    return f"source_pdfs/{instance.id}/source.pdf"


class Document(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="documents")
    filename = models.CharField(max_length=255)
    kind = models.CharField(max_length=16, choices=[("pdf", "pdf"), ("images", "images")])
    status = models.CharField(max_length=16, default="processing")
    error = models.TextField(blank=True, default="")
    # Raw PDF stored on upload and rendered into pages asynchronously by the
    # pdf_ingest job (keeps heavy rendering off web HTTP threads).
    source_pdf = models.FileField(upload_to=pdf_upload_to, blank=True, null=True)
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


class Job(models.Model):
    """Unit of background work, claimed fairly per user in per-lane worker pools.

    Lanes isolate compute types from each other:
      - "ocr": full-page OCR
      - "rec": interactive rect OCR / add-missed-region
      - "llm": LLM re-reads (manual priority=10, background priority=0)
    Round-robin across users via LaneTurn means one user's 50-page PDF can never
    starve another user's 1-page job.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="jobs")
    document = models.ForeignKey(Document, on_delete=models.CASCADE, null=True, blank=True, related_name="jobs")
    page = models.ForeignKey(Page, on_delete=models.CASCADE, null=True, blank=True, related_name="jobs")
    lane = models.CharField(max_length=16, db_index=True)
    kind = models.CharField(max_length=32)
    priority = models.IntegerField(default=0)
    status = models.CharField(max_length=16, default="queued", db_index=True)  # queued|running|done|failed
    rev = models.IntegerField(default=0)  # page prep_rev (OCR) or ocr_rev (LLM) for stale guards + dedupe
    attempts = models.IntegerField(default=0)
    payload = models.JSONField(default=dict, blank=True)
    result = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True, default="")
    # Deferred jobs (e.g. circuit breaker cooldown) are not claimed before this time.
    not_before = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["lane", "status"]),
            models.Index(fields=["owner", "lane", "status"]),
        ]


class LaneTurn(models.Model):
    """Per-(lane, user) last-dispatch timestamp powering round-robin fairness."""
    lane = models.CharField(max_length=16)
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    last_at = models.DateTimeField()

    class Meta:
        unique_together = [("lane", "owner")]


class IdempotencyRecord(models.Model):
    """Durable (owner, Idempotency-Key) response cache for safe POST retries."""
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="idempotency_records")
    key = models.CharField(max_length=80)
    request_hash = models.CharField(max_length=64)
    response_status = models.IntegerField(null=True, blank=True)
    response_body = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("owner", "key")]
