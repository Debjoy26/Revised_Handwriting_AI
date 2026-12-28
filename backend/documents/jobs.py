"""Fair multi-user job queue on Postgres (SQLite-compatible for dev/tests).

Guarantees:
- Atomic claims via compare-and-swap UPDATE (no row-lock contention, works on
  both Postgres SKIP-LOCKED-less CAS and SQLite).
- Per-user round-robin within each priority tier (LaneTurn), so User A's 50-page
  PDF never blocks User B's 1-page upload.
- Work-conserving soft per-user caps: a user above their cap can still use idle
  workers ONLY when no other user is waiting in that lane.
- Priority tiers: manual/interactive jobs always run before background auto jobs.
- Lease heartbeats: crashed workers' jobs are reclaimed after LEASE_SECONDS,
  retried up to MAX_ATTEMPTS, and never stuck "processing" forever.
"""
import os
import threading
from datetime import datetime, timedelta, timezone as dt_timezone

from django.db import IntegrityError, connections
from django.db.models import Count, F, Q, Value
from django.db.models.functions import Greatest
from django.utils import timezone

from config.observability import ensure_trace_id, get_trace_id
from .models import Job, LaneTurn


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


LEASE_SECONDS = _int_env("NBAI_JOB_LEASE_SECONDS", 180)
HEARTBEAT_SECONDS = min(30, max(3, LEASE_SECONDS // 4))
MAX_ATTEMPTS = max(1, _int_env("NBAI_JOB_MAX_ATTEMPTS", 2))
RETRY_BASE_SECONDS = max(0, _int_env("NBAI_JOB_RETRY_BASE_S", 5))


def cap_for_lane(lane: str) -> int:
    defaults = {"ocr": 2, "rec": 3, "llm": 2}
    base = defaults.get(lane, 2)
    return max(1, _int_env("NBAI_USER_CAP_" + lane.upper(), base))


def default_priority(kind: str, payload: dict | None = None) -> int:
    payload = payload or {}
    if kind == "region_reread":
        return 10 if not payload.get("auto") else 0
    if kind in ("region_add", "recognize_rect"):
        return 20
    return 0


def enqueue_job(*, kind: str, lane: str, owner, page=None, document=None, priority: int | None = None,
                rev: int | None = None, payload: dict | None = None, dedupe: bool = True) -> tuple[Job, bool]:
    """Create (or reuse/upgrade) a queued job. Returns (job, created_bool)."""
    payload = dict(payload or {})
    if priority is None:
        priority = default_priority(kind, payload)
    if rev is None and page is not None:
        rev = page.prep_rev if kind == "ocr_page" else (page.ocr_rev if kind == "region_reread" else 0)
    rev = int(rev or 0)
    if document is None and page is not None:
        document = page.document

    if dedupe:
        qs = Job.objects.filter(lane=lane, kind=kind, status__in=("queued", "running"), rev=rev)
        qs = qs.filter(page_id=page.pk if page is not None else None)
        qs = qs.filter(document_id=document.pk if document is not None else None)
        if kind == "region_reread" and "idx" in payload:
            qs = qs.filter(payload__idx=payload["idx"])
        existing = qs.order_by("-priority", "created_at").first()
        if existing is not None:
            # Manual click upgrades a queued background auto job instead of
            # running the same region twice.
            if existing.status == "queued" and (
                (existing.payload or {}).get("auto") and not payload.get("auto")
                or priority > existing.priority
            ):
                merged = dict(existing.payload or {})
                merged.update(payload)
                existing.priority = priority
                existing.payload = merged
                if owner is not None:
                    existing.owner = owner  # clicker owns and can poll the job
                existing.save(update_fields=["priority", "payload", "owner"])
            return existing, False

    payload.setdefault("_trace_id", get_trace_id() or ensure_trace_id())
    job = Job.objects.create(
        owner=owner, page=page, document=document, lane=lane, kind=kind,
        priority=priority, rev=rev, payload=payload, status="queued",
    )
    return job, True


def _fair_order(candidates: list[Job], turn_map: dict) -> list[Job]:
    """Order candidates: priority tiers descending; within a tier round-robin
    across (lane, user) groups ordered by least-recently-dispatched first."""
    by_prio: dict[int, list[Job]] = {}
    for j in candidates:
        by_prio.setdefault(j.priority, []).append(j)
    ordered: list[Job] = []
    min_dt = datetime.min.replace(tzinfo=dt_timezone.utc)
    for prio in sorted(by_prio.keys(), reverse=True):
        groups: dict[tuple, list[Job]] = {}
        for j in by_prio[prio]:
            groups.setdefault((j.lane, j.owner_id), []).append(j)
        group_list = sorted(groups.items(), key=lambda kv: (turn_map.get(kv[0], min_dt), kv[1][0].created_at))
        idx = 0
        while True:
            progressed = False
            for _key, items in group_list:
                if idx < len(items):
                    ordered.append(items[idx])
                    progressed = True
            if not progressed:
                break
            idx += 1
    return ordered


def requeue_stale(lanes: list[str], now=None) -> int:
    """Reclaim running jobs whose lease expired (worker crashed/stopped)."""
    now = now or timezone.now()
    cutoff = now - timedelta(seconds=LEASE_SECONDS)
    stale = list(Job.objects.filter(lane__in=lanes, status="running", started_at__lt=cutoff))
    n = 0
    for j in stale:
        if j.attempts < MAX_ATTEMPTS:
            n += Job.objects.filter(pk=j.pk, status="running").update(status="queued", started_at=None, not_before=None)
        else:
            n += Job.objects.filter(pk=j.pk, status="running").update(
                status="failed", finished_at=now, error="job lease expired (worker stopped responding)"
            )
    return n


def claim_next_job(lanes: list[str] | tuple, worker_id: str | None = None) -> Job | None:
    """Claim the next fair, non-over-cap job atomically (or None if nothing ready)."""
    lane_list = list(lanes)
    if not lane_list:
        return None
    now = timezone.now()
    cutoff = now - timedelta(seconds=LEASE_SECONDS)
    due_q = Q(not_before__isnull=True) | Q(not_before__lte=now)

    def _fetch_candidates() -> list[Job]:
        cands = list(
            Job.objects.filter(lane__in=lane_list, status="queued").filter(due_q)
            .order_by("-priority", "created_at")[:300]
        )
        # Guarantee EVERY waiting user is represented even if another user has
        # >300 jobs queued ahead of them (otherwise fair round-robin couldn't see B).
        present = {j.owner_id for j in cands}
        all_waiting = list(
            Job.objects.filter(lane__in=lane_list, status="queued").filter(due_q)
            .values_list("owner_id", flat=True).distinct()[:200]
        )
        missing = [uid for uid in all_waiting if uid not in present]
        for uid in missing[:50]:
            cands.extend(list(
                Job.objects.filter(lane__in=lane_list, status="queued", owner_id=uid).filter(due_q)
                .order_by("-priority", "created_at")[:3]
            ))
        return cands

    candidates = _fetch_candidates()
    if not candidates:
        if requeue_stale(lane_list, now):
            candidates = _fetch_candidates()
        if not candidates:
            return None

    running_map = {
        row["owner_id"]: row["n"]
        for row in Job.objects.filter(lane__in=lane_list, status="running", started_at__gte=cutoff)
        .values("owner_id").annotate(n=Count("id"))
    }
    waiting_owners = {j.owner_id for j in candidates}
    turn_map = {
        (t.lane, t.owner_id): t.last_at
        for t in LaneTurn.objects.filter(lane__in=lane_list)
    }

    for job in _fair_order(candidates, turn_map):
        # Soft cap: skip over-cap user only when someone else is also waiting.
        other_waiting = bool(waiting_owners - {job.owner_id})
        if other_waiting and running_map.get(job.owner_id, 0) >= cap_for_lane(job.lane):
            continue
        claimed = Job.objects.filter(pk=job.pk, status="queued").update(
            status="running", started_at=now, attempts=job.attempts + 1
        )
        if claimed == 1:
            try:
                LaneTurn.objects.update_or_create(
                    lane=job.lane, owner_id=job.owner_id, defaults={"last_at": now}
                )
            except IntegrityError:
                LaneTurn.objects.filter(lane=job.lane, owner_id=job.owner_id).update(last_at=now)
            job.refresh_from_db()
            return job
    # If every candidate belonged to over-cap users (e.g. waiting user got taken meanwhile),
    # make one work-conserving pass without the soft cap so workers never idle needlessly.
    for job in _fair_order(candidates, turn_map):
        claimed = Job.objects.filter(pk=job.pk, status="queued").update(
            status="running", started_at=now, attempts=job.attempts + 1
        )
        if claimed == 1:
            try:
                LaneTurn.objects.update_or_create(
                    lane=job.lane, owner_id=job.owner_id, defaults={"last_at": now}
                )
            except IntegrityError:
                LaneTurn.objects.filter(lane=job.lane, owner_id=job.owner_id).update(last_at=now)
            job.refresh_from_db()
            return job
    return None


def heartbeat(job_id) -> None:
    Job.objects.filter(pk=job_id, status="running").update(started_at=timezone.now())


def complete_job(job_id, result: dict | None = None) -> None:
    Job.objects.filter(pk=job_id, status="running").update(
        status="done", result=result or {}, finished_at=timezone.now(), error=""
    )


def defer_job(job_id, delay_seconds: float) -> None:
    """Requeue without burning an attempt (circuit breaker cooldown / busy lane).

    Undo the +1 attempt added at claim time and hold job until not_before.
    """
    now = timezone.now()
    Job.objects.filter(pk=job_id, status="running").update(
        status="queued",
        started_at=None,
        not_before=now + timedelta(seconds=max(1.0, float(delay_seconds))),
        attempts=Greatest(F("attempts") - Value(1), Value(0)),
    )


def fail_job(job_id, error: str, retryable: bool = True) -> None:
    now = timezone.now()
    j = Job.objects.filter(pk=job_id).values("attempts", "status").first()
    if j is None or j["status"] != "running":
        return
    if retryable and j["attempts"] < MAX_ATTEMPTS:
        # Exponential backoff (5s, 10s, 20s... by default) so retries don't fire
        # instantly into an `ocr-service` container that is still restarting.
        backoff = min(120.0, float(RETRY_BASE_SECONDS) * (2 ** max(0, j["attempts"] - 1))) if RETRY_BASE_SECONDS else 0.0
        Job.objects.filter(pk=job_id, status="running").update(
            status="queued", started_at=None, error=str(error)[:2000],
            not_before=(now + timedelta(seconds=backoff)) if backoff > 0 else None,
        )
    else:
        Job.objects.filter(pk=job_id, status="running").update(
            status="failed", finished_at=now, not_before=None, error=str(error)[:2000]
        )


def jobs_ahead(job: Job) -> int:
    """Approximate queue position (only meaningful while queued)."""
    if job.status != "queued":
        return 0
    return Job.objects.filter(lane=job.lane, status="queued").filter(
        priority__gt=job.priority
    ).count() + Job.objects.filter(
        lane=job.lane, status="queued", priority=job.priority, created_at__lt=job.created_at
    ).count()


def safe_close_connections() -> None:
    """Close obsolete connections ONLY when not inside an open atomic block.

    Django's close_old_connections() has no in_atomic_block guard: inside a
    transaction (TestCase, ATOMIC_REQUESTS, outer atomic block) its autocommit
    check forcibly closes a live transaction's connection (fatal on Postgres).
    """
    for conn in connections.all(initialized_only=True):
        try:
            if not conn.in_atomic_block:
                conn.close_if_unusable_or_obsolete()
        except Exception:
            pass


class LeaseKeeper:
    """Background heartbeat thread for one running job; closes its DB connection."""

    def __init__(self, job_id, interval: int | None = None):
        self.job_id = job_id
        self.interval = interval or HEARTBEAT_SECONDS
        self._stop = threading.Event()
        self._t = None

    def __enter__(self):
        def run():
            try:
                safe_close_connections()
                while not self._stop.wait(self.interval):
                    try:
                        heartbeat(self.job_id)
                    except Exception:
                        pass
            finally:
                safe_close_connections()

        self._t = threading.Thread(target=run, daemon=True)
        self._t.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        if self._t is not None:
            self._t.join(timeout=2)
        safe_close_connections()
