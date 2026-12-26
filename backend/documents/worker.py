"""Job handlers and bounded worker loop (Phase 1: queue-driven, multi-user).

Lanes (Job.lane) isolate compute from each other and from web HTTP threads:
  - "ocr": full-page OCR jobs ("ocr_page"), auto LLM per-region jobs are on "llm"
  - "rec": interactive rect jobs ("region_add", "recognize_rect")
  - "llm": LLM re-reads ("region_reread"): manual priority=10, background auto priority=0

Fairness (jobs.py): per-user round-robin per lane (LaneTurn), priority tiers,
work-conserving soft per-user caps, lease heartbeats, stale-job recovery.
Raw OCR (`page.raw_text`) is immutable once recognized; user transcript edits
(`edited_text`) are never overwritten by background jobs.
"""
import io
import logging
import os
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

import requests
from django.conf import settings
from django.db import close_old_connections, transaction
from django.utils import timezone

from .jobs import (
    LeaseKeeper, claim_next_job, complete_job, enqueue_job, fail_job, requeue_stale,
)
from .models import Document, Job, Page
from .working_image import crop_polygon, render

log = logging.getLogger(__name__)


class NonRetryableJobError(Exception):
    """Job failed in a way that must not be retried (e.g. bad input, lane off)."""


# ---------------------------------------------------------------------------
# Enqueueing (called from HTTP views — fast, no threads spawned, no compute here)
# ---------------------------------------------------------------------------

def enqueue_document(doc_id) -> list:
    """Enqueue page-OCR jobs for pages of a document whose prep needs OCR.

    Never spawns OS threads: jobs are claimed fairly by worker processes.
    Returns the Job objects (existing or newly created).
    """
    try:
        doc = Document.objects.get(pk=doc_id)
    except Document.DoesNotExist:
        return []
    jobs = []
    for p in doc.pages.order_by("page_no"):
        if p.ocr_rev == p.prep_rev and p.status in ("recognized", "no_text"):
            continue
        job, _created = enqueue_job(
            kind="ocr_page", lane="ocr", owner=doc.owner, page=p, document=doc,
            priority=0, rev=p.prep_rev, payload={}, dedupe=True,
        )
        jobs.append(job)
    if jobs:
        Document.objects.filter(pk=doc.pk).update(status="processing", error="")
    _reconcile_document(doc.pk)
    return jobs


def sweep_unscheduled_pages(limit: int = 50) -> int:
    """Self-healing safety net: any page needing OCR (prep_rev != ocr_rev, status
    queued/processing) with NO active ocr job gets a job enqueued.

    Covers pages copied from SQLite during cutover or pages orphaned if a queue
    entry was lost. Never creates duplicates (enqueue_document dedupes on rev).
    """
    from django.db.models import F

    candidates = list(
        Page.objects.filter(status__in=("queued", "processing")).exclude(ocr_rev=F("prep_rev"))
        .order_by("updated_at")[:limit]
    )
    touched_docs = set()
    scheduled = 0
    for p in candidates:
        has_active = Job.objects.filter(
            page_id=p.pk, lane="ocr", kind="ocr_page", status__in=("queued", "running")
        ).exists()
        if has_active or p.document_id in touched_docs:
            continue
        touched_docs.add(p.document_id)
        scheduled += len(enqueue_document(p.document_id))
    return scheduled


def enqueue_auto_llm_jobs(page: Page) -> list:
    """Enqueue per-region background LLM jobs (lane 'llm', priority 0, auto=True).

    One job per meaningful region (>=3 non-space chars) that has no llmText yet,
    so per-user fairness and manual priority apply per region — a big page's
    auto LLM never blocks another user's manual re-read.
    """
    jobs = []
    if os.environ.get("NBAI_AUTO_LLM_PASS", "1").strip() == "0":
        return jobs
    import re

    skip_re = re.compile(r"\S{3,}")
    max_cap = os.environ.get("NBAI_LLM_MAX_LINES", "").strip()
    max_lines = max(1, int(max_cap)) if max_cap.isdigit() else 500
    for idx, reg in enumerate(page.regions or []):
        if len(jobs) >= max_lines:
            break
        if reg.get("llmText"):
            continue
        if not skip_re.search(str(reg.get("text", "") or "")):
            continue
        job, _ = enqueue_job(
            kind="region_reread", lane="llm", owner=page.document.owner, page=page, document=page.document,
            priority=0, rev=page.ocr_rev, payload={"idx": idx, "auto": True}, dedupe=True,
        )
        jobs.append(job)
    return jobs


# ---------------------------------------------------------------------------
# Domain handlers (run inside workers, outside any DB transaction during HTTP)
# ---------------------------------------------------------------------------

def _box_of(reg: dict) -> list:
    b = reg.get("box")
    if isinstance(b, list) and len(b) == 4:
        return [float(v) for v in b]
    poly = reg.get("polygon") or []
    xs = [float(p[0]) for p in poly] or [0.0]
    ys = [float(p[1]) for p in poly] or [0.0]
    return [min(xs), min(ys), max(xs), max(ys)]


def _insert_region_index(regions: list, x0: float, y0: float, x1: float, y1: float) -> int:
    """Spatial reading-order index for a new box (top-to-bottom, left-to-right)."""
    cy, rh, cx = (y0 + y1) / 2.0, max(y1 - y0, 1.0), (x0 + x1) / 2.0
    for j, reg in enumerate(regions):
        bx0, by0, bx1, by1 = _box_of(reg)
        ey, eh, ex = (by0 + by1) / 2.0, max(by1 - by0, 1.0), (bx0 + bx1) / 2.0
        if abs(ey - cy) < 0.5 * min(eh, rh):
            if ex > cx:
                return j
        elif ey > cy:
            return j
    return len(regions)


def _locate_spans(text: str, texts: list) -> list:
    """Sequential separator-aware spans for region texts in transcript (never wraps)."""
    spans = []
    cursor = 0
    n = len(text)
    for raw0 in texts:
        raw = str(raw0 or "")
        if not raw:
            spans.append((cursor, cursor))
            continue
        s = -1
        p = cursor
        while p < n and text[p].isspace():
            p += 1
        if text.startswith(raw, cursor):
            s = cursor
        elif text.startswith(raw, p):
            s = p
        else:
            at = text.find(raw, cursor)
            while at >= 0:
                before_ok = at == 0 or not text[at - 1].isalnum()
                after = at + len(raw)
                after_ok = after >= n or not text[after].isalnum()
                if before_ok and after_ok:
                    s = at
                    break
                at = text.find(raw, at + 1)
        if s < 0:
            spans.append((-1, -1))
        else:
            spans.append((s, s + len(raw)))
            cursor = s + len(raw)
    return spans


def store_region_llm(page_pk, idx: int, text: str, source: str = "llm", ocr_rev=None, only_if_missing: bool = False):
    """Atomically set regions[idx].llmText on the latest stored regions list.

    Row-locked so two workers can never overwrite each other's regions JSON.
    Touches ONLY index idx; raw text is never mutated.
    """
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


def _ocr_page(page) -> tuple:
    """Returns (status, raw_text, regions) for CURRENT prep. No DB writes.

    Transient failures (network error, 5xx, 429, invalid JSON) raise RuntimeError
    so the job queue retries them; permanent 4xx/413 return outcome 'failed'.
    """
    with page.image.open("rb") as f:
        original = f.read()
    try:
        data, _, _ = render(original, page.prep or {})
    except ValueError:
        data = original  # fall back to the stored bytes; service still validates
    try:
        r = requests.post(
            settings.OCR_SERVICE_URL.rstrip("/") + "/ocr",
            files={"image": ("page.png", data, "image/png")},
            timeout=600,  # busy pages on a slow CPU can legitimately take minutes
        )
    except requests.RequestException as e:
        raise RuntimeError(f"ocr transport error: {e}") from e
    if r.status_code in (413, 400, 415, 422):
        return "failed", "", []
    if r.status_code >= 500 or r.status_code == 429:
        raise RuntimeError(f"ocr service transient status {r.status_code}")
    if r.status_code >= 400:
        return "failed", "", []
    try:
        body = r.json()
    except ValueError as e:
        raise RuntimeError("ocr service returned non-JSON") from e
    if body.get("outcome") == "recognized":
        return "recognized", body.get("rawText", ""), body.get("regions", [])
    return "no_text", "", []


def _reconcile_document(doc_id) -> None:
    """Update document status from page states once no page-OCR jobs are active."""
    try:
        doc = Document.objects.get(pk=doc_id)
    except Document.DoesNotExist:
        return
    current = list(doc.pages.order_by("page_no"))
    if not current:
        doc.status = "failed"
        doc.error = "no pages"
        doc.save(update_fields=["status", "error"])
        return
    pending_jobs = Job.objects.filter(document_id=doc_id, lane="ocr", status__in=("queued", "running")).exists()
    stale_pages = [p for p in current if p.ocr_rev != p.prep_rev]
    if pending_jobs or stale_pages:
        if doc.status != "processing":
            Document.objects.filter(pk=doc_id).update(status="processing")
        return
    ok = sum(1 for p in current if p.status in ("recognized", "no_text"))
    failed = sum(1 for p in current if p.status == "failed")
    doc.status = "ready" if ok else "failed"
    doc.error = "" if ok else f"all {failed} page(s) failed"
    doc.save(update_fields=["status", "error"])


def run_ocr_page(page_id, expected_rev: int | None = None) -> dict:
    """OCR one page for a given prep_rev, with stale-rev guards and LLM job fan-out."""
    try:
        p = Page.objects.get(pk=page_id)
    except Page.DoesNotExist:
        return {"skipped": "page gone"}
    rev = p.prep_rev if expected_rev is None else expected_rev
    if p.ocr_rev == rev and p.status in ("recognized", "no_text"):
        _reconcile_document(p.document_id)
        return {"skipped": "already processed", "rev": rev}
    Page.objects.filter(pk=p.pk, prep_rev=rev).update(status="processing")

    outcome, raw, regions = _ocr_page(p)
    if outcome == "failed":
        # Store failure for this rev so page never sits in "processing" forever.
        Page.objects.filter(pk=p.pk, prep_rev=rev).update(
            status="failed", raw_text="", regions=[], ocr_rev=rev
        )
        _reconcile_document(p.document_id)
        return {"outcome": "failed", "rev": rev}

    update = {"raw_text": raw, "status": outcome, "regions": regions, "ocr_rev": rev}
    current_edited = Page.objects.filter(pk=p.pk).values_list("edited_text", flat=True).get()
    if not current_edited:
        update["edited_text"] = raw
    updated = Page.objects.filter(pk=p.pk, prep_rev=rev).update(**update)
    if updated and outcome == "recognized":
        p.refresh_from_db()
        # Background auto LLM suggestions are fair low-priority jobs on 'llm' lane.
        enqueue_auto_llm_jobs(p)
    _reconcile_document(p.document_id)
    return {"outcome": outcome if updated else "stale_discarded", "rev": rev}


def run_region_reread(page_id, idx: int, auto: bool = False, ocr_rev: int | None = None) -> dict:
    """LLM/TrOCR re-read of one region; writes only regions[idx].llmText."""
    try:
        page = Page.objects.get(pk=page_id)
    except Page.DoesNotExist:
        raise NonRetryableJobError("page not found")
    regions = page.regions or []
    if idx < 0 or idx >= len(regions):
        raise NonRetryableJobError("no such region")
    if ocr_rev is not None and page.ocr_rev != ocr_rev:
        return {"skipped": "stale ocr_rev", "index": idx}
    if auto and regions[idx].get("llmText"):
        return {"skipped": "already has llmText", "index": idx, "region": regions[idx]}

    poly = regions[idx].get("polygon")
    if not poly:
        raise NonRetryableJobError("region has no polygon")
    try:
        with page.image.open("rb") as f:
            data = f.read()
        png, _, _ = render(data, page.prep or {})
        crop = crop_polygon(png, poly)
    except Exception as e:
        raise NonRetryableJobError(f"crop failed: {type(e).__name__}: {e}")

    before = regions[idx - 1].get("text", "") if idx > 0 else ""
    after = regions[idx + 1].get("text", "") if idx + 1 < len(regions) else ""
    try:
        r = requests.post(
            settings.OCR_SERVICE_URL.rstrip("/") + "/ocr-reread",
            files={"image": ("region.png", crop, "image/png")},
            data={"before": before, "after": after},
            timeout=300,
        )
    except requests.RequestException as e:
        raise RuntimeError(f"re-read service unavailable: {e}")

    if r.status_code == 503:
        raise NonRetryableJobError("no re-read lane enabled on the OCR service")
    if r.status_code == 400:
        raise NonRetryableJobError(f"re-read rejected ({r.status_code})")
    if r.status_code >= 500:
        raise RuntimeError(f"re-read failed ({r.status_code})")
    try:
        body = r.json()
    except ValueError:
        raise RuntimeError("invalid re-read response")

    updated = store_region_llm(
        page.pk, idx, body.get("text", ""), body.get("source", "llm"),
        ocr_rev=ocr_rev if ocr_rev is not None else None, only_if_missing=auto,
    )
    if updated is None:
        return {"skipped": "page/rev changed", "index": idx}
    return {"index": idx, "region": updated}


def _render_and_crop_rect(page, rect):
    from PIL import Image as PilImage

    try:
        rx0, ry0, rx1, ry1 = (int(v) for v in rect)
    except (TypeError, ValueError):
        raise NonRetryableJobError("rect must be [x0,y0,x1,y1]")
    with page.image.open("rb") as f:
        data = f.read()
    try:
        png, ww, wh = render(data, page.prep or {})
    except ValueError as e:
        raise NonRetryableJobError(str(e))
    x0, y0 = max(rx0, 0), max(ry0, 0)
    x1, y1 = min(rx1, ww), min(ry1, wh)
    if x1 - x0 < 8 or y1 - y0 < 8:
        raise NonRetryableJobError("rect too small")
    img = PilImage.open(io.BytesIO(png)).crop((x0, y0, x1, y1))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue(), (x0, y0, x1, y1)


def run_region_add(page_id, rect, kind: str = "line", caret=None) -> dict:
    """Add OCR-missed area(s) as real regions WITHOUT cropping the rest of the page."""
    try:
        page = Page.objects.get(pk=page_id)
    except Page.DoesNotExist:
        raise NonRetryableJobError("page not found")
    crop_bytes, (x0, y0, x1, y1) = _render_and_crop_rect(page, rect)
    base_url = settings.OCR_SERVICE_URL.rstrip("/")

    def post_ocr(endpoint: str, timeout: int):
        r = requests.post(
            base_url + endpoint,
            files={"image": ("rect.png", crop_bytes, "image/png")},
            timeout=timeout,
        )
        if r.status_code >= 500 or r.status_code == 429:
            raise RuntimeError(f"ocr service busy/unavailable ({r.status_code})")
        r.raise_for_status()
        return r.json()

    try:
        if kind == "line":
            body = post_ocr("/ocr-line", 180)
            candidates = [{
                "polygon": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
                "box": [x0, y0, x1, y1],
                "text": body.get("rawText", ""),
                "detScore": 1.0,
                "recScore": float(body.get("score", 0.0) or 0.0),
                "lowConfidence": False,
                "manual": True,
            }]
        else:
            body = post_ocr("/ocr", 300)
            sub = body.get("regions") or []
            candidates = []
            for s in sub:
                poly = [[float(px) + x0, float(py) + y0] for px, py in (s.get("polygon") or [])]
                if len(poly) != 4:
                    continue
                bx0, by0, bx1, by1 = (s.get("box") or [0, 0, 0, 0])
                candidates.append({
                    "polygon": poly,
                    "box": [bx0 + x0, by0 + y0, bx1 + x0, by1 + y0],
                    "text": s.get("text", ""),
                    "detScore": float(s.get("detScore", 1.0) or 1.0),
                    "recScore": float(s.get("recScore", 0.0) or 0.0),
                    "lowConfidence": bool(s.get("lowConfidence", False)),
                    "manual": True,
                })
            if not candidates:
                b2 = post_ocr("/ocr-line", 180)
                candidates = [{
                    "polygon": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
                    "box": [x0, y0, x1, y1],
                    "text": b2.get("rawText", ""),
                    "detScore": 1.0,
                    "recScore": float(b2.get("score", 0.0) or 0.0),
                    "lowConfidence": False,
                    "manual": True,
                }]
    except requests.HTTPError as e:
        raise NonRetryableJobError(f"recognizer error: {e}")
    except requests.RequestException as e:
        raise RuntimeError(f"recognizer unavailable: {e}")

    with transaction.atomic():
        p = Page.objects.select_for_update().get(pk=page.pk)
        regions = list(p.regions or [])
        cur_text = p.edited_text or ""
        added_indices = []

        for cand in candidates:
            ix0, iy0, ix1, iy1 = cand["box"]
            insert_idx = _insert_region_index(regions, ix0, iy0, ix1, iy1)
            reg_text = str(cand.get("text", "") or "").strip()
            cand = dict(cand, text=reg_text)

            if reg_text:
                old_spans = _locate_spans(cur_text, [r.get("text", "") for r in regions])
                prev_sp = next((old_spans[j] for j in range(insert_idx - 1, -1, -1) if old_spans[j][0] >= 0), None)
                next_sp = next((old_spans[k] for k in range(insert_idx, len(old_spans)) if old_spans[k][0] >= 0), None)
                if not cur_text.strip():
                    cur_text = reg_text
                elif prev_sp is not None and next_sp is not None and prev_sp[1] <= next_sp[0]:
                    sep = cur_text[prev_sp[1]:next_sp[0]]
                    sep_char = "\n" if "\n" in sep else " "
                    at = next_sp[0]
                    cur_text = cur_text[:at] + reg_text + sep_char + cur_text[at:]
                elif prev_sp is not None:
                    at = prev_sp[1]
                    cur_text = cur_text[:at] + "\n" + reg_text + cur_text[at:]
                elif next_sp is not None:
                    at = next_sp[0]
                    cur_text = cur_text[:at] + reg_text + "\n" + cur_text[at:]
                else:
                    at = caret if (caret is not None and 0 <= caret <= len(cur_text)) else len(cur_text)
                    bsep = "" if at == 0 or cur_text[at - 1] in " \n" else " "
                    asep = "" if at == len(cur_text) or cur_text[at:at + 1] in " \n" else " "
                    cur_text = cur_text[:at] + bsep + reg_text + asep + cur_text[at:]

            regions.insert(insert_idx, cand)
            added_indices.append(insert_idx)

        Page.objects.filter(pk=p.pk).update(
            regions=regions, edited_text=cur_text, edited_dirty=True if added_indices else p.edited_dirty,
        )

    return {
        "indices": added_indices,
        "index": added_indices[0] if added_indices else None,
        "regions": regions,
        "edited_text": cur_text,
        "count": len(added_indices),
    }


def run_recognize_rect(page_id, rect, kind: str = "selection") -> dict:
    """Preview OCR of a drawn rectangle (no region/transcript changes)."""
    try:
        page = Page.objects.get(pk=page_id)
    except Page.DoesNotExist:
        raise NonRetryableJobError("page not found")
    crop_bytes, _ = _render_and_crop_rect(page, rect)
    endpoint = "/ocr-line" if kind == "line" else "/ocr"
    try:
        r = requests.post(
            settings.OCR_SERVICE_URL.rstrip("/") + endpoint,
            files={"image": ("sel.png", crop_bytes, "image/png")},
            timeout=180,
        )
        if r.status_code >= 500:
            raise RuntimeError(f"recognizer error ({r.status_code})")
        r.raise_for_status()
        body = r.json()
    except requests.HTTPError as e:
        raise NonRetryableJobError(f"recognizer error: {e}")
    except requests.RequestException as e:
        raise RuntimeError(f"recognizer unavailable: {e}")

    if kind == "line":
        return {"text": body.get("rawText", ""), "score": body.get("score", 0.0)}
    regs = body.get("regions", [])
    return {
        "text": body.get("rawText", ""),
        "regions": regs,
        "score": regs[0].get("recScore", 0.0) if regs else 0.0,
    }


HANDLERS = {
    "ocr_page": lambda job: run_ocr_page(job.page_id, expected_rev=job.rev),
    "region_reread": lambda job: run_region_reread(
        job.page_id, int(job.payload.get("idx", -1)),
        auto=bool(job.payload.get("auto")), ocr_rev=job.rev,
    ),
    "region_add": lambda job: run_region_add(
        job.page_id, job.payload.get("rect", []), kind=job.payload.get("kind", "line"),
        caret=job.payload.get("caret"),
    ),
    "recognize_rect": lambda job: run_recognize_rect(
        job.page_id, job.payload.get("rect", []), kind=job.payload.get("kind", "selection"),
    ),
}


# ---------------------------------------------------------------------------
# Execution wrappers (lease heartbeats, retries, failure cleanup)
# ---------------------------------------------------------------------------

def execute_job(job: Job, with_heartbeat: bool = True) -> str:
    """Run one claimed job to done/failed/requeued. Returns final job status."""
    from django.db import close_old_connections as _close

    handler = HANDLERS.get(job.kind)
    if handler is None:
        fail_job(job.pk, f"unknown job kind {job.kind}", retryable=False)
        return "failed"

    try:
        if with_heartbeat:
            with LeaseKeeper(job.pk):
                result = handler(job)
        else:
            result = handler(job)
        complete_job(job.pk, result if isinstance(result, dict) else {"result": result})
        if job.kind == "ocr_page" and job.document_id:
            _reconcile_document(job.document_id)
        _close()
        return "done"
    except NonRetryableJobError as e:
        fail_job(job.pk, str(e), retryable=False)
        _on_job_permanent_failure(job, str(e))
        _close()
        return "failed"
    except Exception as e:
        log.warning("job %s (%s) failed attempt %s: %r", job.pk, job.kind, job.attempts, e)
        fail_job(job.pk, f"{type(e).__name__}: {e}", retryable=True)
        j = Job.objects.filter(pk=job.pk).values("status", "error").first()
        _close()
        if j and j["status"] == "failed":
            _on_job_permanent_failure(job, j["error"])
        return j["status"] if j else "failed"


def _on_job_permanent_failure(job: Job, error: str) -> None:
    """Ensure a failed OCR job never leaves a page stuck in 'processing' forever."""
    if job.kind == "ocr_page" and job.page_id:
        Page.objects.filter(pk=job.page_id, prep_rev=job.rev).exclude(ocr_rev=job.rev).update(
            status="failed", ocr_rev=job.rev, raw_text="", regions=[],
        )
        if job.document_id:
            _reconcile_document(job.document_id)


def run_jobs_once(lanes=("ocr", "rec", "llm"), limit: int = 1000) -> int:
    """Process available jobs synchronously in this thread (tests / --once)."""
    close_old_connections()
    done_count = 0
    for _ in range(limit):
        job = claim_next_job(list(lanes))
        if job is None:
            break
        execute_job(job, with_heartbeat=False)
        done_count += 1
    close_old_connections()
    return done_count


# ---------------------------------------------------------------------------
# Backward-compatible synchronous runner (used by tests patching enqueue_document)
# ---------------------------------------------------------------------------

def _run_locked(doc_id: str) -> None:
    """Run a document's OCR synchronously in-process (test helper; no threads)."""
    try:
        doc = Document.objects.get(pk=doc_id)
    except Document.DoesNotExist:
        return
    for p in doc.pages.order_by("page_no"):
        p.refresh_from_db()
        if p.ocr_rev == p.prep_rev:
            continue
        run_ocr_page(p.pk, expected_rev=p.prep_rev)
    _reconcile_document(doc.pk)


# ---------------------------------------------------------------------------
# Long-lived worker loop (management command entrypoint)
# ---------------------------------------------------------------------------

_STOP = False


def request_stop(*_args) -> None:
    global _STOP
    _STOP = True


def run_worker_loop(lanes=("ocr", "rec"), concurrency: int = 2, poll_seconds: float = 1.5) -> None:
    """Bounded pool of threads claiming from the fair job queue until SIGTERM.

    Fixed thread count per worker process: never spawns unbounded threads.
    """
    import signal
    import socket

    global _STOP
    _STOP = False
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    lanes = list(lanes)
    concurrency = max(1, int(concurrency))
    worker_id = f"{socket.gethostname()}:{os.getpid()}"
    last_stale_check = 0.0
    log.info("runworker started lanes=%s concurrency=%s id=%s", lanes, concurrency, worker_id)

    with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="nbai-worker") as pool:
        active = set()
        while not _STOP:
            done = {f for f in active if f.done()}
            for f in done:
                try:
                    f.result()
                except Exception as e:
                    log.warning("worker future crashed: %r", e)
            active -= done

            now = time.time()
            if now - last_stale_check > 20:
                requeue_stale(lanes)
                if "ocr" in lanes:
                    try:
                        sweep_unscheduled_pages()
                    except Exception as e:
                        log.warning("sweep_unscheduled_pages error: %r", e)
                last_stale_check = now

            claimed_any = False
            while len(active) < concurrency and not _STOP:
                job = claim_next_job(lanes, worker_id=worker_id)
                if job is None:
                    break
                active.add(pool.submit(execute_job, job, True))
                claimed_any = True

            if not claimed_any and not active:
                time.sleep(poll_seconds)
            elif active:
                # Wake promptly as soon as any job finishes.
                wait(set(active), timeout=0.5, return_when=FIRST_COMPLETED)

    # Executor context manager waits for in-flight jobs to finish before exit.
    close_old_connections()
    log.info("runworker stopped cleanly")
