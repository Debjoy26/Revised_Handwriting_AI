"""Idempotency-Key middleware for authenticated POST requests.

Backs retries & double-clicks with an atomic DB unique constraint on
(owner, key):
- First request executes and caches its 2xx response body + status.
- Retry with the same key (and identical body hash) replays the stored response
  without executing the handler again (no duplicate documents/regions).
- Same key with a different body returns 409 Conflict.
- In-flight concurrent duplicate returns 409 so the client polls/retries safely.
- 5xx responses or exceptions clear the pending record so a genuine retry works.
"""
import hashlib
import logging

from django.db import IntegrityError, transaction
from django.http import HttpResponse

log = logging.getLogger(__name__)


class IdempotencyMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        header = (request.META.get("HTTP_IDEMPOTENCY_KEY") or "").strip()
        if (
            not header
            or request.method != "POST"
            or not request.path.startswith("/api/")
            or len(header) > 80
            or "/api/login/" in request.path
            or "/api/signup/" in request.path
        ):
            return self.get_response(request)

        u = getattr(request, "user", None)
        if u is None or not getattr(u, "is_authenticated", False):
            return self.get_response(request)

        from documents.models import IdempotencyRecord

        try:
            body = request.body
        except Exception:
            body = b""
        h = hashlib.sha256((request.get_full_path() + "|").encode() + body).hexdigest()

        try:
            with transaction.atomic():  # savepoint: safe inside TestCase / Postgres transactions
                rec = IdempotencyRecord.objects.create(owner=u, key=header, request_hash=h)
        except IntegrityError:
            # Lost the race to a concurrent request with the same key.
            rec = IdempotencyRecord.objects.filter(owner=u, key=header).first()
            if rec is None:
                return self.get_response(request)
            if rec.request_hash != h:
                return HttpResponse(
                    '{"detail":"Idempotency-Key reused with a different payload"}',
                    status=409, content_type="application/json",
                )
            if rec.response_status is not None:
                resp = HttpResponse(rec.response_body, status=rec.response_status, content_type="application/json")
                resp["Idempotent-Replay"] = "1"
                return resp
            return HttpResponse(
                '{"detail":"duplicate request with this Idempotency-Key is still in progress"}',
                status=409, content_type="application/json",
            )

        try:
            response = self.get_response(request)
        except Exception:
            try:
                IdempotencyRecord.objects.filter(pk=rec.pk, response_status__isnull=True).delete()
            except Exception:
                pass  # never mask the original view exception
            raise

        try:
            if response.status_code in (200, 201, 202) and hasattr(response, "content"):
                IdempotencyRecord.objects.filter(pk=rec.pk).update(
                    response_status=response.status_code,
                    response_body=response.content.decode("utf-8"),
                )
            else:
                IdempotencyRecord.objects.filter(pk=rec.pk, response_status__isnull=True).delete()
        except Exception as e:
            log.warning("idempotency store failed: %s", e)
        return response
