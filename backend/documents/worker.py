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
import os
import re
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
        elif outcome == "recognized":
            # LLM pass runs in the BACKGROUND after recognition — the page is
            # usable immediately, opinions attach as they complete. Inline LLM
            # made /ocr exceed every downstream timeout; this is the fix.
            _spawn_llm_pass(p.pk, p.prep_rev)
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


_llm_pass_semaphore = threading.Semaphore(1)  # one background LLM pass at a time on CPU
_manual_reread_busy = threading.Event()       # manual re-read in flight -> background yields


def store_region_llm(page_pk, idx: int, text: str, source: str = "llm", ocr_rev=None, only_if_missing: bool = False):
    """Atomically set regions[idx].llmText on the latest stored regions list.

    Row-locked so a manual re-read and the background pass can never overwrite
    each other's regions JSON. Touches ONLY index idx; raw text is never mutated.
    only_if_missing=True (background pass) never overwrites an existing opinion.
    Returns the region dict, or None if the page/index/ocr_rev is gone.
    """
    from .models import Page

    with transaction.atomic():
        try:
            p = Page.objects.select_for_update().get(pk=page_pk)
        except Page.DoesNotExist:
            return None
        if ocr_rev is not None and p.ocr_rev != ocr_rev:
            return None
        regions = list(p.regions or [])
        if idx < 0 or idx >= len(regions):
            return None
        if only_if_missing and regions[idx].get("llmText"):
            return dict(regions[idx])
        regions[idx] = dict(regions[idx])
        regions[idx]["llmText"] = text
        regions[idx]["llmSource"] = source or "llm"
        Page.objects.filter(pk=page_pk).update(regions=regions)
        return regions[idx]


def _spawn_llm_pass(page_pk: str, ocr_rev: int) -> None:
    """Fire-and-forget background LLM pass for a freshly recognized page (ON by
    default; NBAI_AUTO_LLM_PASS=0 disables). Only fills missing opinions and
    yields to manual re-reads, so it never clobbers the region being worked on."""
    if os.environ.get("NBAI_AUTO_LLM_PASS", "1").strip() == "0":
        return
    t = threading.Thread(target=_llm_pass, args=(page_pk, ocr_rev), daemon=True)
    t.start()


def _llm_pass(page_pk: str, ocr_rev: int) -> None:
    """Sequential qwen re-read of this page's meaningful regions (bounded),
    writing llmText into stored regions as calls complete. Skips quietly when
    no lane is enabled (ocr-service returns 503) or the page changed."""
    from .models import Page

    from django.db import close_old_connections

    max_cap = os.environ.get("NBAI_LLM_MAX_LINES", "").strip()
    # Default: cover ALL meaningful regions on the page (not just 8 lines).
    max_lines = max(1, int(max_cap)) if max_cap.isdigit() else 500
    skip_re = re.compile(r"\S{3,}")
    with _llm_pass_semaphore:
        try:
            close_old_connections()
            done = 0
            for idx in range(2000):
                # Yield immediately while the user manually re-reads a region.
                while _manual_reread_busy.is_set():
                    time.sleep(0.5)
                p = Page.objects.get(pk=page_pk)
                if p.ocr_rev != ocr_rev or p.status != "recognized":
                    return  # page changed meanwhile; opinions are stale by definition
                regions = p.regions or []
                if idx >= len(regions):
                    return
                reg = regions[idx]
                text = str(reg.get("text", "") or "")
                if not skip_re.search(text) or reg.get("llmText"):
                    continue
                if done >= max_lines:
                    return
                before = str(regions[idx - 1].get("text", "")) if idx > 0 else ""
                after = str(regions[idx + 1].get("text", "")) if idx + 1 < len(regions) else ""
                # Crop exactly like the region thumbnail (working-image pixels).
                from .working_image import crop_polygon, render

                with p.image.open("rb") as f:
                    original = f.read()
                try:
                    png, _, _ = render(original, p.prep or {})
                    crop = crop_polygon(png, regions[idx]["polygon"])
                except Exception:
                    continue
                r = requests.post(
                    settings.OCR_SERVICE_URL.rstrip("/") + "/ocr-reread",
                    files={"image": ("region.png", crop, "image/png")},
                    data={"before": before, "after": after},
                    timeout=300,
                )
                if r.status_code == 503:
                    return  # lane not enabled
                if r.status_code != 200:
                    continue
                body = r.json()
                if not body.get("text"):
                    continue
                updated = store_region_llm(page_pk, idx, body["text"], body.get("source", "llm"),
                                           ocr_rev=ocr_rev, only_if_missing=True)
                if updated is None:
                    return
                done += 1
        except Page.DoesNotExist:
            return
        except Exception as e:
            log.info("llm pass page %s stopped: %s", page_pk, e)
        finally:
            close_old_connections()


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
