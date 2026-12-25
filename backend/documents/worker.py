"""DB-polled thread worker (v1, no Celery): one ocr-service call per queued page.

Two guards, mirroring the desktop JobTicket + single inference slot:
1. Revision guard: Page.prep_rev bumps on every prep change; Page.ocr_rev records
   which revision was processed. A result is stored only if its revision is still
   current (conditional UPDATE), so rapid changes converge on the latest prep.
2. Single OCR slot: a page is processed only after claiming the global slot
   (no other page "processing") inside one transaction; stale claims older than
   the lease are stolen. This keeps native ORT memory bounded and works across
   processes (gunicorn workers), not just threads.
"""
import datetime
import logging
import threading
import time

import requests
from django.conf import settings
from django.db import close_old_connections, transaction
from django.utils import timezone

log = logging.getLogger(__name__)

SLOT_LEASE_SECONDS = int(getattr(settings, "OCR_SLOT_LEASE_SECONDS", 600))

# Serialize runs in-process too, so the common single-process case never
# even contends on the DB slot. Correctness comes from the guards above.
_RUN_LOCK = threading.Lock()


def enqueue_document(doc_id) -> None:
    t = threading.Thread(target=_run, args=(str(doc_id),), daemon=True)
    t.start()


def _run(doc_id: str) -> None:
    from .models import Document, Page

    close_old_connections()
    try:
        with _RUN_LOCK:
            _run_locked(doc_id)
    except Exception as e:
        # Never die silently: a stuck "processing" page that polls forever is
        # worse than a clear failure. Record what happened and fail the doc.
        from django.db import models as dj_models

        log.warning("ocr worker crashed for document %s: %r", doc_id, e)
        try:
            doc = Document.objects.get(pk=doc_id)
            current = list(doc.pages.order_by("page_no"))
            stuck = [p for p in current if p.ocr_rev != p.prep_rev]
            if stuck:
                Page.objects.filter(pk__in=[p.pk for p in stuck]).update(
                    status="failed", raw_text="", regions=[], ocr_rev=dj_models.F("prep_rev"),
                )
            doc.status = "failed"
            doc.error = f"worker error: {type(e).__name__}: {e}"[:500]
            doc.save(update_fields=["status", "error"])
        except Exception:
            pass
    finally:
        close_old_connections()


def _claim_slot(page_pk) -> str:
    """Try to claim the global OCR slot for a page. Returns done|claimed|wait.

    - done: page already processed for its current prep (or gone).
    - claimed: we now hold the slot (status -> processing, lease renewed).
    - wait: another page holds a fresh claim; caller should sleep and retry.
    Stale claims (older than the lease) are stealable, so a crashed run
    cannot wedge the queue for longer than the lease.
    """
    from .models import Page

    cutoff = timezone.now() - datetime.timedelta(seconds=SLOT_LEASE_SECONDS)
    with transaction.atomic():
        try:
            p = Page.objects.select_for_update().get(pk=page_pk)
        except Page.DoesNotExist:
            return "done"
        if p.ocr_rev == p.prep_rev:
            return "done"
        other_busy = (
            Page.objects.filter(status="processing")
            .exclude(pk=p.pk)
            .exclude(updated_at__lt=cutoff)
            .exists()
        )
        if other_busy:
            return "wait"
        if p.status == "processing" and p.updated_at >= cutoff:
            return "wait"  # fresh claim held by some run (possibly a duplicate of this one)
        p.status = "processing"
        p.save(update_fields=["status", "updated_at"])
        return "claimed"


def _run_locked(doc_id: str) -> None:
    from .models import Document, Page

    try:
        doc = Document.objects.get(pk=doc_id)
    except Document.DoesNotExist:
        return
    for page in doc.pages.order_by("page_no"):
        while True:
            res = _claim_slot(page.pk)
            if res == "done":
                break
            if res == "claimed":
                break
            log.info("ocr slot busy, page %s waiting", page.pk)
            time.sleep(2)
        p = Page.objects.get(pk=page.pk)
        if p.ocr_rev == p.prep_rev:
            continue  # finished meanwhile (or nothing to do)
        if p.status != "processing":
            continue  # lost it; another pass will converge
        outcome, raw, regions = _ocr_page(p)
        # Store only if no newer prep arrived mid-flight.
        # Desktop parity: a fresh recognition fills the editable transcript
        # with a copy of the raw text (never touches existing edits —
        # re-extracts keep them, which is also what the 409 confirm protects).
        update = {"raw_text": raw, "status": outcome, "regions": regions, "ocr_rev": p.prep_rev}
        current_edited = Page.objects.filter(pk=p.pk).values_list("edited_text", flat=True).get()
        if not current_edited:
            update["edited_text"] = raw
        updated = Page.objects.filter(pk=p.pk, prep_rev=p.prep_rev).update(**update)
        if not updated:
            log.info("discarded stale result for page %s", p.pk)
    # Reconcile the document.
    current = list(doc.pages.order_by("page_no"))
    if any(p.ocr_rev != p.prep_rev for p in current):
        enqueue_document(doc_id)  # a newer prep arrived mid-run; converge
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
            timeout=600,  # busy pages on a slow CPU can legitimately take minutes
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
