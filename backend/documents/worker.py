"""DB-polled thread worker (v1, no Celery): one ocr-service call per queued page.

Raw OCR is write-once: only raw_text + status change here; edited_text is user-only.
"""
import logging
import threading

import requests
from django.conf import settings
from django.db import close_old_connections

log = logging.getLogger(__name__)


def enqueue_document(doc_id) -> None:
    t = threading.Thread(target=_run, args=(str(doc_id),), daemon=True)
    t.start()


def _run(doc_id: str) -> None:
    from .models import Document

    close_old_connections()
    try:
        doc = Document.objects.prefetch_related("pages").get(pk=doc_id)
    except Document.DoesNotExist:
        return
    ok = failed = 0
    for page in doc.pages.order_by("page_no"):
        if page.status not in ("queued",):
            continue
        try:
            with page.image.open("rb") as f:
                data = f.read()
            r = requests.post(
                settings.OCR_SERVICE_URL.rstrip("/") + "/ocr",
                files={"image": ("page.png", data, "image/png")},
                timeout=180,
            )
            if r.status_code == 413:
                page.status, page.raw_text = "failed", ""
                page.save(update_fields=["status", "raw_text"])
                failed += 1
                continue
            r.raise_for_status()
            body = r.json()
            page.raw_text = body.get("rawText", "")
            page.status = "recognized" if body.get("outcome") == "recognized" else "no_text"
            page.save(update_fields=["raw_text", "status"])
            ok += 1
        except Exception as e:
            log.warning("ocr page %s failed: %s", page.pk, e)
            page.status = "failed"
            page.save(update_fields=["status"])
            failed += 1
    doc.status = "ready" if ok else "failed"
    if not ok:
        doc.error = f"all {failed} page(s) failed"
    doc.save(update_fields=["status", "error"])
    close_old_connections()
