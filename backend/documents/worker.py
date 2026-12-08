"""DB-polled thread worker (v1, no Celery): one ocr-service call per queued page.

Stale-result guard: Page.prep_rev bumps on every prep change; Page.ocr_rev
records which revision was processed. A page is (re)processed while
ocr_rev != prep_rev, and its result is written only if the revision is still
current (conditional UPDATE). Concurrent runs therefore converge on the
latest prep instead of last-writer-wins on stale pixels.
"""
import logging
import threading

import requests
from django.conf import settings
from django.db import close_old_connections

log = logging.getLogger(__name__)

# Serialize document runs in-process to avoid duplicate OCR work; correctness
# comes from the revision guards, so a missed lock would only waste time.
_RUN_LOCK = threading.Lock()


def enqueue_document(doc_id) -> None:
    t = threading.Thread(target=_run, args=(str(doc_id),), daemon=True)
    t.start()


def _run(doc_id: str) -> None:
    close_old_connections()
    with _RUN_LOCK:
        _run_locked(doc_id)
    close_old_connections()


def _run_locked(doc_id: str) -> None:
    from .models import Document, Page

    try:
        doc = Document.objects.get(pk=doc_id)
    except Document.DoesNotExist:
        return
    for page in doc.pages.order_by("page_no"):
        p = Page.objects.get(pk=page.pk)
        if p.ocr_rev == p.prep_rev:
            continue  # already processed for the current prep
        outcome, raw, regions = _ocr_page(p)
        # Store only if no newer prep arrived mid-flight.
        updated = Page.objects.filter(pk=p.pk, prep_rev=p.prep_rev).update(
            raw_text=raw, status=outcome, regions=regions, ocr_rev=p.prep_rev
        )
        if not updated:
            log.info("discarded stale result for page %s", p.pk)
    # Reconcile the document.
    current = list(doc.pages.order_by("page_no"))
    if any(p.ocr_rev != p.prep_rev for p in current):
        enqueue_document(doc_id)  # a newer prep arrived; run again
        return
    ok = sum(1 for p in current if p.status in ("recognized", "no_text"))
    failed = sum(1 for p in current if p.status == "failed")
    doc.status = "ready" if ok else "failed"
    doc.error = "" if ok else f"all {failed} page(s) failed"
    doc.save(update_fields=["status", "error"])


def _ocr_page(page) -> tuple:
    """Returns (status, raw_text, regions) for the page's CURRENT prep. No DB writes."""
    from .working_image import render

    try:
        with page.image.open("rb") as f:
            original = f.read()
        try:
            data, _, _ = render(original, page.prep or {})
        except ValueError:
            data = original  # fall back to the stored bytes; service still validates
        r = requests.post(
            settings.OCR_SERVICE_URL.rstrip("/") + "/ocr",
            files={"image": ("page.png", data, "image/png")},
            timeout=180,
        )
        if r.status_code == 413:
            return "failed", "", []
        r.raise_for_status()
        body = r.json()
        if body.get("outcome") == "recognized":
            return "recognized", body.get("rawText", ""), body.get("regions", [])
        return "no_text", "", []
    except Exception as e:
        log.warning("ocr page %s failed: %s", page.pk, e)
        return "failed", "", []
