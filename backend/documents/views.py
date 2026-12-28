"""Documents API: upload whole PDF or many images, poll status, edit copy.

Raw OCR is immutable. PATCH may only write edited_text.
"""
import pymupdf  # PyMuPDF (note: `import fitz` is deprecated upstream)
from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from rest_framework import generics, permissions, serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from config.pagination import DocumentPagination
from config.throttling import OcrQuotaThrottle, WriteThrottle
from .models import Document, Page
from .region_ignore import apply_region_ignored, page_transcript_text, strip_ignored_flags
from .worker import enqueue_document


class PageSerializer(serializers.ModelSerializer):
    class Meta:
        model = Page
        fields = ["id", "page_no", "image", "raw_text", "edited_text", "status", "prep", "regions", "expected_text"]
        read_only_fields = ["id", "page_no", "image", "raw_text", "status", "prep", "regions"]


class DocumentListSerializer(serializers.ModelSerializer):
    """Lightweight library-list serializer: no nested pages/regions or full combined text.

    Uses `page_count` annotated via Count("pages") in get_queryset -> constant SQL
    queries (no N+1) and a tiny payload that stays fast for 100+ users.
    """
    page_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Document
        fields = ["id", "filename", "kind", "status", "error", "page_count", "created"]
        read_only_fields = ["id", "filename", "kind", "status", "error", "page_count", "created"]


class DocumentSerializer(serializers.ModelSerializer):
    pages = PageSerializer(many=True, read_only=True)
    combined_text = serializers.SerializerMethodField()

    class Meta:
        model = Document
        fields = ["id", "filename", "kind", "status", "error", "pages", "combined_text", "created"]
        read_only_fields = ["id", "filename", "kind", "status", "error"]

    def get_combined_text(self, obj: Document) -> str:
        return "\n\n".join(page_transcript_text(p) for p in obj.pages.all())


def _reject_encrypted(doc: "pymupdf.Document") -> None:
    if doc.needs_pass or doc.is_encrypted:
        raise ValueError("encrypted PDFs are rejected")
    if doc.embfile_names():
        raise ValueError("PDFs with embedded files are rejected")


def _validate_image(name: str, data: bytes) -> str | None:
    """Pre-decode guard for one uploaded image. Returns a skip reason or None.

    Mirrors the desktop Add Images policy: unusable files are listed and
    skipped, never silently dropped and never fatal to the batch.
    """
    import io

    from PIL import Image as PilImage
    from PIL import UnidentifiedImageError

    try:
        from pillow_heif import register_heif_opener
        register_heif_opener()
    except ImportError:
        pass

    if len(data) > settings.MAX_IMAGE_BYTES:
        return f"larger than {settings.MAX_IMAGE_BYTES // (1024 * 1024)} MiB — try a smaller photo or lower resolution"
    if len(data) == 0:
        return "empty file"
    try:
        with PilImage.open(io.BytesIO(data)) as img:
            fmt, (w, h) = img.format, img.size  # header only: no raster decoded yet
            if fmt not in ("JPEG", "PNG", "HEIF", "HEIC", "MPO"):
                return "unsupported format (JPEG/PNG/HEIC only)"
            if w * h > settings.MAX_IMAGE_PIXELS:
                mp = settings.MAX_IMAGE_PIXELS / 1e6
                return f"more than {mp:.0f} megapixels — try a smaller photo"
            img.load()  # full decode: catches truncation/corruption
    except (UnidentifiedImageError, OSError, ValueError):
        return "unreadable or not a JPEG/PNG/HEIC image"
    return None


def _normalize_image(name: str, data: bytes) -> tuple:
    """Phone HEIC photos -> JPEG, and huge photos -> working size.

    The detector never sees more than 4000px per side, so capping stored
    pages at MAX_WORKING_SIDE loses no OCR information while bounding disk
    and RAM. EXIF orientation is baked in (downstream decoders then no-op).
    Returns (name, data); on any failure returns the input untouched so the
    precise decode stages downstream report the problem instead.
    """
    import io

    from django.conf import settings as dj_settings
    from PIL import Image as PilImage
    from PIL import ImageOps as PilOps

    cap = dj_settings.MAX_WORKING_SIDE
    try:
        with PilImage.open(io.BytesIO(data)) as img:
            img = PilOps.exif_transpose(img)
            fmt = (img.format or "").upper()
            ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
            is_heic = fmt in ("HEIF", "HEIC", "MPO") or ext in ("heic", "heif")
            is_png = (fmt == "PNG" or ext == "png") and not is_heic
            w, h = img.size
            if not is_heic and max(w, h) <= cap:
                return name, data  # nothing to change
            if max(w, h) > cap:
                scale = cap / max(w, h)
                img = img.resize((max(int(round(w * scale)), 1), max(int(round(h * scale)), 1)), PilImage.LANCZOS)
            buf = io.BytesIO()
            base = name.rsplit(".", 1)[0] if "." in name else name
            if is_png:
                img.save(buf, format="PNG", optimize=True)
                return name, buf.getvalue()
            img.convert("RGB").save(buf, format="JPEG", quality=92)
            return base + ".jpg", buf.getvalue()
    except Exception:
        return name, data


class DocumentListCreate(generics.ListCreateAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = DocumentSerializer
    throttle_scope = "uploads"
    throttle_classes = [WriteThrottle, OcrQuotaThrottle]

    pagination_class = DocumentPagination

    def get_serializer_class(self):
        return DocumentListSerializer if self.request.method == "GET" else DocumentSerializer

    def get_queryset(self):
        from django.db.models import Count

        qs = Document.objects.filter(owner=self.request.user).annotate(page_count=Count("pages")).order_by("-created", "id")
        if self.request.method == "GET":
            q = (self.request.query_params.get("q") or "").strip()[:120]
            if q:
                qs = qs.filter(filename__icontains=q)
        return qs

    def create(self, request, *args, **kwargs):
        self._skipped: list = []
        resp = super().create(request, *args, **kwargs)
        if self._skipped:
            resp.data["skipped"] = self._skipped
        from audit.models import log
        log(request, "document_created", f'{resp.data.get("id")} {resp.data.get("filename", "")}')
        return resp

    @transaction.atomic
    def perform_create(self, serializer):
        files = self.request.FILES.getlist("files")
        if not files:
            raise serializers.ValidationError("no files uploaded")
        first = files[0]
        is_pdf = first.name.lower().endswith(".pdf") or first.content_type == "application/pdf"
        kind = "pdf" if (is_pdf and len(files) == 1) else "images"
        if kind == "pdf":
            from django.core.files.base import ContentFile

            from .jobs import enqueue_job

            data = first.read()
            if len(data) > settings.MAX_PDF_BYTES:
                raise serializers.ValidationError("PDF too large")
            # Fast header-only validation; actual page rendering runs in worker jobs.
            try:
                with pymupdf.open(stream=data, filetype="pdf") as pdf:
                    _reject_encrypted(pdf)
                    if pdf.page_count > settings.MAX_PDF_PAGES:
                        raise ValueError("too many pages")
            except ValueError as e:
                raise serializers.ValidationError(str(e))
            doc = serializer.save(owner=self.request.user, filename=first.name, kind=kind)
            doc.source_pdf.save("source.pdf", ContentFile(data), save=True)
            enqueue_job(
                kind="pdf_ingest", lane="ocr", priority=0, owner=self.request.user,
                page=None, document=doc, payload={}, dedupe=True,
            )
            return
        # images: validate each file up front; skip bad ones with a reason
        # instead of failing the whole batch (desktop Add Images parity).
        valid: list = []
        for f in files:
            data = f.read()
            reason = _validate_image(f.name, data)
            if reason is None:
                iname, idata = _normalize_image(f.name, data)
                valid.append((iname, idata))
            else:
                self._skipped.append({"name": f.name, "reason": reason})
        if not valid:
            raise serializers.ValidationError(
                {"non_field_errors": ["no usable images"], "skipped": self._skipped}
            )
        doc = serializer.save(owner=self.request.user, filename=first.name, kind=kind)
        self._ingest_image_bytes(doc, valid)
        enqueue_document(doc.pk)

    def _ingest_images(self, doc: Document, files) -> None:
        items = []
        for f in files:
            data = f.read()
            name, norm = _normalize_image(f.name, data)
            items.append((name, norm))
        self._ingest_image_bytes(doc, items)

    def _ingest_image_bytes(self, doc: Document, items) -> None:
        from django.core.files.base import ContentFile
        for i, (name, data) in enumerate(items, start=1):
            page = Page(document=doc, page_no=i, status="queued")
            page.image.save(name, ContentFile(data))
            page.save()

    def _ingest_pdf(self, doc: Document, uploaded) -> None:
        self._ingest_pdf_bytes(doc, uploaded.read())

    def _ingest_pdf_bytes(self, doc: Document, data: bytes) -> None:
        from django.core.files.base import ContentFile
        pdf = pymupdf.open(stream=data, filetype="pdf")
        try:
            _reject_encrypted(pdf)
            if pdf.page_count > settings.MAX_PDF_PAGES:
                raise ValueError("too many pages")
            for i, pg in enumerate(pdf, start=1):
                # Bound memory/time: render so the page is at most ~8 MP
                # (min 72, max 300 DPI). The engine downsamples internally
                # from there (detector caps the long side at 4000 px).
                area_pt = max(pg.rect.width * pg.rect.height, 1.0)
                dpi = int(min(300.0, max(72.0, 72.0 * (8_000_000 / area_pt) ** 0.5)))
                pix = pg.get_pixmap(dpi=dpi)
                img = pix.tobytes("png")
                page = Page(document=doc, page_no=i, status="queued")
                page.image.save(f"page-{i:03d}.png", ContentFile(img))
                page.save()
        finally:
            pdf.close()


class DocumentDetail(generics.RetrieveAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = DocumentSerializer

    def get_queryset(self):
        return Document.objects.filter(owner=self.request.user).prefetch_related("pages")


class PageUpdate(generics.UpdateAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = PageSerializer
    http_method_names = ["patch"]

    def get_queryset(self):
        return Page.objects.filter(document__owner=self.request.user)

    def perform_update(self, serializer):
        from audit.models import log
        serializer.save()
        if "edited_text" in self.request.data:
            Page.objects.filter(pk=serializer.instance.pk).update(edited_dirty=True)
            log(self.request, "page_edited", str(serializer.instance.pk))
        if "expected_text" in self.request.data:
            log(self.request, "expected_text_set", str(serializer.instance.pk))


class PagePrepUpdate(generics.UpdateAPIView):
    """Change working-image prep (turns/straighten/crop) or reset it.

    A prep change clears raw_text and re-queues OCR. If the page has edits
    and `confirm` is not true, answers 409 so the UI can ask first.
    A turn or straighten always clears any crop (its rect belonged to the
    previous frame), mirroring the desktop rule.
    """

    permission_classes = [permissions.IsAuthenticated]
    serializer_class = PageSerializer
    http_method_names = ["patch"]

    def get_queryset(self):
        return Page.objects.filter(document__owner=self.request.user)

    def update(self, request, *args, **kwargs):
        from .working_image import normalize_prep

        page = self.get_object()
        data = request.data or {}
        if data.get("reset"):
            new_prep = {"quarterTurnsCw": 0, "fineDegrees": 0.0, "crop": None}
            turns_changed = True
        else:
            try:
                new_prep = normalize_prep({
                    "quarterTurnsCw": data.get("quarterTurnsCw", (page.prep or {}).get("quarterTurnsCw", 0)),
                    "fineDegrees": data.get("fineDegrees", (page.prep or {}).get("fineDegrees", 0.0)),
                    "crop": data.get("crop", (page.prep or {}).get("crop")),
                })
            except ValueError as e:
                raise serializers.ValidationError(str(e))
            old = page.prep or {}
            turns_changed = (
                new_prep["quarterTurnsCw"] != old.get("quarterTurnsCw", 0)
                or new_prep["fineDegrees"] != old.get("fineDegrees", 0.0)
            )
            if turns_changed:
                new_prep["crop"] = None  # crop rect belonged to the previous frame
        # Confirm only for real user edits: a pristine raw copy is not an edit
        # (mirrors the desktop dirty tracker — programmatic fills don't count).
        if page.edited_dirty and not data.get("confirm"):
            return Response(
                {"detail": "page has edits; confirm to discard results", "code": "confirm_overwrite"},
                status=409,
            )
        from audit.models import log as audit_log
        audit_log(request, "prep_changed", f"{page.pk} {new_prep}")
        page.prep = new_prep
        page.prep_rev = (page.prep_rev or 0) + 1
        page.raw_text = ""
        page.regions = []
        page.status = "queued"
        page.save(update_fields=["prep", "prep_rev", "raw_text", "regions", "status"])
        page.document.status = "processing"
        page.document.error = ""
        page.document.save(update_fields=["status", "error"])
        enqueue_document(page.document_id)
        return Response(self.get_serializer(page).data)


class PageWorkingImage(generics.RetrieveAPIView):
    """The rendered working image (original + turns/straighten/crop) as PNG."""

    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Page.objects.filter(document__owner=self.request.user)

    def retrieve(self, request, *args, **kwargs):
        from django.http import HttpResponse

        from .working_image import render

        page = self.get_object()
        with page.image.open("rb") as f:
            data = f.read()
        try:
            png, _, _ = render(data, page.prep or {})
        except ValueError as e:
            raise serializers.ValidationError(str(e))
        return HttpResponse(png, content_type="image/png")


class PageRegionCrop(generics.RetrieveAPIView):
    """The exact recognizer-crop thumbnail for one region (working-image pixels)."""

    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Page.objects.filter(document__owner=self.request.user)

    def retrieve(self, request, *args, **kwargs):
        from django.http import HttpResponse

        from .working_image import crop_polygon, render

        page = self.get_object()
        try:
            idx = int(kwargs.get("idx", -1))
            poly = page.regions[idx]["polygon"]
        except (IndexError, KeyError, TypeError, ValueError):
            return Response({"detail": "no such region"}, status=404)
        with page.image.open("rb") as f:
            data = f.read()
        try:
            png, _, _ = render(data, page.prep or {})
        except ValueError as e:
            raise serializers.ValidationError(str(e))
        try:
            thumb = crop_polygon(png, poly)
        except ValueError as e:
            raise serializers.ValidationError(str(e))
        return HttpResponse(thumb, content_type="image/png")


class DocumentDelete(generics.DestroyAPIView):
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Document.objects.filter(owner=self.request.user)

    def perform_destroy(self, instance):
        from audit.models import log
        log(self.request, "document_deleted", f"{instance.pk} {instance.filename}")
        super().perform_destroy(instance)


class PageDelete(generics.DestroyAPIView):
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Page.objects.filter(document__owner=self.request.user)

    def perform_destroy(self, instance):
        from audit.models import log
        log(self.request, "page_deleted", str(instance.pk))
        doc = instance.document
        super().perform_destroy(instance)
        for i, p in enumerate(doc.pages.order_by("page_no"), start=1):
            if p.page_no != i:
                p.page_no = i
                p.save(update_fields=["page_no"])


class PageRestore(generics.UpdateAPIView):
    """Restore Raw: copy raw_text back over edited_text (explicit user action)."""

    permission_classes = [permissions.IsAuthenticated]
    serializer_class = PageSerializer
    http_method_names = ["patch"]

    def get_queryset(self):
        return Page.objects.filter(document__owner=self.request.user)

    def update(self, request, *args, **kwargs):
        page = self.get_object()
        from audit.models import log
        log(request, "page_restored", str(page.pk))
        page.edited_text = page.raw_text
        page.edited_dirty = False  # restored to pristine
        page.regions = strip_ignored_flags(page.regions or [])
        page.save(update_fields=["edited_text", "edited_dirty", "regions"])
        return Response(self.get_serializer(page).data)


class PageReextract(generics.UpdateAPIView):
    """Re-run OCR on a page. 409 when the transcript has edits unless confirmed."""

    permission_classes = [permissions.IsAuthenticated]
    serializer_class = PageSerializer
    http_method_names = ["patch"]

    def get_queryset(self):
        return Page.objects.filter(document__owner=self.request.user)

    def update(self, request, *args, **kwargs):
        from audit.models import log

        page = self.get_object()
        if page.edited_dirty and not request.data.get("confirm"):
            return Response(
                {"detail": "re-extract replaces results; transcript edits are kept but raw will change",
                 "code": "confirm_overwrite"},
                status=409,
            )
        page.raw_text = ""
        page.regions = []
        page.status = "queued"
        page.ocr_rev = page.prep_rev - 1  # force one more worker pass for the same prep
        page.save(update_fields=["raw_text", "regions", "status", "ocr_rev"])
        page.document.status = "processing"
        page.document.error = ""
        page.document.save(update_fields=["status", "error"])
        log(request, "page_reextracted", str(page.pk))
        enqueue_document(page.document_id)
        return Response(self.get_serializer(page).data)


class DocumentMovePage(generics.UpdateAPIView):
    """Swap a page with its neighbor (direction up|down). Desktop ▲/▼ parity."""

    permission_classes = [permissions.IsAuthenticated]
    serializer_class = DocumentSerializer

    def get_queryset(self):
        return Document.objects.filter(owner=self.request.user).prefetch_related("pages")

    def update(self, request, *args, **kwargs):
        from audit.models import log
        doc = self.get_object()
        log(request, "pages_moved", str(doc.pk))
        try:
            page_id = str(request.data.get("page_id", ""))
            direction = request.data.get("direction")
            pages = list(doc.pages.order_by("page_no"))
            idx = next(i for i, p in enumerate(pages) if str(p.pk) == page_id)
            j = idx - 1 if direction == "up" else idx + 1 if direction == "down" else idx
            if j < 0 or j >= len(pages) or j == idx:
                raise ValueError("cannot move")
            pages[idx].page_no, pages[j].page_no = pages[j].page_no, pages[idx].page_no
            pages[idx].save(update_fields=["page_no"])
            pages[j].save(update_fields=["page_no"])
        except (ValueError, StopIteration) as e:
            raise serializers.ValidationError(str(e) or "bad move")
        return Response(self.get_serializer(doc).data)


def _validated_rect(data) -> list:
    try:
        x0, y0, x1, y1 = (int(v) for v in (data.get("rect") or []))
    except (TypeError, ValueError):
        raise serializers.ValidationError("rect must be [x0,y0,x1,y1]")
    if x1 - x0 < 8 or y1 - y0 < 8:
        raise serializers.ValidationError("rect too small")
    return [x0, y0, x1, y1]


class PageRegionAdd(APIView):
    """Async (202): enqueue OCR-missed area recovery without cropping the page.

    Worker runs kind='line' recognizer-only (/ocr-line) or kind='selection' det+rec
    with recognizer-only fallback, inserts regions in spatial reading order and
    updates edited_text. Poll GET /api/jobs/<job_id>/ for result.
    """

    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [OcrQuotaThrottle]

    def post(self, request, *args, **kwargs):
        from .jobs import enqueue_job

        page = Page.objects.filter(document__owner=request.user, pk=kwargs["pk"]).first()
        if page is None:
            return Response({"detail": "not found"}, status=404)
        rect = _validated_rect(request.data)
        kind = request.data.get("kind", "line")
        if kind not in ("line", "selection"):
            raise serializers.ValidationError("kind must be line|selection")
        try:
            caret = int(request.data["caret"]) if request.data.get("caret") is not None else None
        except (TypeError, ValueError):
            caret = None
        job, _ = enqueue_job(
            kind="region_add", lane="rec", priority=20, owner=request.user, page=page, document=page.document,
            payload={"rect": rect, "kind": kind, "caret": caret}, dedupe=False,
        )
        return Response({"job_id": str(job.id), "status": job.status, "kind": job.kind}, status=202)


class PageRegionReread(APIView):
    """Async (202): enqueue LLM/TrOCR re-read of one stored region (manual priority).

    Returns immediately with job_id so web HTTP threads are never held open for
    model calls. Poll GET /api/jobs/<job_id>/ for {result: {index, region}}.
    Raw text is never modified — opinion lands in regions[idx].llmText.
    """

    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [OcrQuotaThrottle]

    def post(self, request, *args, **kwargs):
        from .jobs import enqueue_job

        page = Page.objects.filter(document__owner=request.user, pk=kwargs["pk"]).first()
        if page is None:
            return Response({"detail": "not found"}, status=404)
        try:
            idx = int(kwargs.get("idx", -1))
            if idx < 0 or idx >= len(page.regions or []):
                raise IndexError(idx)
        except (IndexError, TypeError, ValueError):
            return Response({"detail": "no such region"}, status=404)
        if (page.regions[idx] or {}).get("ignored"):
            return Response({"detail": "region is ignored"}, status=400)
        job, _ = enqueue_job(
            kind="region_reread", lane="llm", priority=10, owner=request.user, page=page, document=page.document,
            rev=page.ocr_rev, payload={"idx": idx, "auto": False}, dedupe=True,
        )
        return Response({"job_id": str(job.id), "status": job.status, "index": idx}, status=202)


class PageRecognize(APIView):
    """Async (202): targeted preview OCR of a drawn rect (selection or line)."""

    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [OcrQuotaThrottle]

    def post(self, request, *args, **kwargs):
        from .jobs import enqueue_job

        page = Page.objects.filter(document__owner=request.user, pk=kwargs["pk"]).first()
        if page is None:
            return Response({"detail": "not found"}, status=404)
        rect = _validated_rect(request.data)
        kind = request.data.get("kind", "selection")
        if kind not in ("selection", "line"):
            raise serializers.ValidationError("kind must be selection|line")
        job, _ = enqueue_job(
            kind="recognize_rect", lane="rec", priority=20, owner=request.user, page=page, document=page.document,
            payload={"rect": rect, "kind": kind}, dedupe=False,
        )
        return Response({"job_id": str(job.id), "status": job.status, "kind": job.kind}, status=202)


class PageRegionRereadAll(APIView):
    """Async (202): enqueue manual LLM re-reads for all meaningful regions in ONE
    HTTP request (counts once against OcrQuotaThrottle, avoids 429 on long pages).
    Per-user fair queue + lane round-robin still govern worker execution order."""

    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [OcrQuotaThrottle]

    def post(self, request, *args, **kwargs):
        from .jobs import enqueue_job

        page = Page.objects.filter(document__owner=request.user, pk=kwargs["pk"]).first()
        if page is None:
            return Response({"detail": "not found"}, status=404)
        regions = page.regions or []
        items = []
        for idx, reg in enumerate(regions):
            if reg.get("ignored"):
                continue
            t = str(reg.get("text", "") or "").strip()
            if len(t) < 3:
                continue
            job, _ = enqueue_job(
                kind="region_reread", lane="llm", priority=10, owner=request.user,
                page=page, document=page.document, rev=page.ocr_rev,
                payload={"idx": idx, "auto": False}, dedupe=True,
            )
            items.append({"job_id": str(job.id), "index": idx, "status": job.status})
        return Response({"jobs": items, "count": len(items)}, status=202)


class PageRegionIgnore(APIView):
    """Ignore or restore a region (false positive box). Raw OCR stays immutable.

    Writes only `regions[idx]["ignored"]` metadata and removes/restores that region's
    span in `edited_text` so exports/PDF/combined view exclude ignored content.
    """

    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = []

    def post(self, request, pk, idx):
        from audit.models import log
        with transaction.atomic():
            page = Page.objects.select_for_update().filter(
                document__owner=request.user, pk=pk
            ).first()
            if page is None:
                return Response({"detail": "not found"}, status=404)
            try:
                i = int(idx)
            except (TypeError, ValueError):
                return Response({"detail": "invalid region"}, status=400)
            regions = page.regions or []
            if i < 0 or i >= len(regions):
                return Response({"detail": "no such region"}, status=404)
            raw_ignore = request.data.get("ignore", True)
            if isinstance(raw_ignore, str):
                ignore_flag = raw_ignore.strip().lower() not in ("0", "false", "no", "")
            else:
                ignore_flag = bool(raw_ignore)
            new_regions, new_text = apply_region_ignored(
                regions, page.edited_text or "", i, ignore_flag
            )
            Page.objects.filter(pk=page.pk).update(
                regions=new_regions, edited_text=new_text, edited_dirty=True
            )
            log(request, "region_ignored" if ignore_flag else "region_unignored", f"{page.pk} {i}")
            page.refresh_from_db()
        return Response(PageSerializer(page).data)


class JobsBatchStatusView(APIView):
    """Batch owner-scoped poll for multiple jobs in one cheap request (max 100)."""

    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = []

    def post(self, request):
        from .models import Job

        raw_ids = request.data.get("job_ids") or []
        if not isinstance(raw_ids, list):
            return Response({"detail": "job_ids must be a list"}, status=400)
        ids = [str(x) for x in raw_ids[:100]]
        if not ids:
            return Response({"jobs": []})
        rows = Job.objects.filter(owner=request.user, pk__in=ids)
        by_id = {str(j.id): j for j in rows}
        out = []
        for jid in ids:
            j = by_id.get(jid)
            if j is None:
                continue
            out.append({
                "id": str(j.id), "status": j.status, "kind": j.kind,
                "result": j.result or {}, "error": j.error or "",
            })
        return Response({"jobs": out})


class JobStatusView(APIView):
    """Owner-scoped lightweight poll endpoint for async jobs. Never throttled (GET)."""

    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = []

    def get(self, request, pk):
        from .jobs import jobs_ahead
        from .models import Job

        job = Job.objects.filter(owner=request.user, pk=pk).first()
        if job is None:
            return Response({"detail": "not found"}, status=404)
        return Response({
            "id": str(job.id),
            "kind": job.kind,
            "lane": job.lane,
            "status": job.status,
            "position": jobs_ahead(job),
            "result": job.result or {},
            "error": job.error or "",
            "created_at": job.created_at,
            "finished_at": job.finished_at,
        })


class IdentityView(APIView):
    """Build identity line: engine identity from ocr-service (status line parity)."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        import requests
        from django.conf import settings
        from django.core.cache import cache

        from config.observability import get_trace_id
        from .circuit import CircuitOpenError, check as circuit_check, record_failure, record_success

        cached_ident = cache.get("identity_str")
        try:
            circuit_check("ocr_http")
            r = requests.get(
                settings.OCR_SERVICE_URL.rstrip("/") + "/health",
                timeout=3,  # short API timeout — never hang page load on engine check
                headers={"X-Request-ID": get_trace_id()},
            )
            if r.ok:
                ident = r.json().get("identity", "?")
                record_success("ocr_http")
                cache.set("identity_str", ident, 60)
            else:
                record_failure("ocr_http")
                ident = cached_ident or "ocr unavailable"
        except CircuitOpenError:
            ident = (str(cached_ident) + " (cached)") if cached_ident else "ocr-service temporarily unavailable (circuit open)"
        except requests.RequestException:
            record_failure("ocr_http")
            ident = cached_ident or "ocr unavailable"
        return Response({"identity": ident})


class DocumentEval(generics.RetrieveAPIView):
    """Per-page + aggregate CER/WER of raw OCR vs the page's expected text.

    Pages without expected text are listed unscored. Nothing is modified.
    """

    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Document.objects.filter(owner=self.request.user).prefetch_related("pages")

    def retrieve(self, request, *args, **kwargs):
        from .eval import evaluate_pages

        doc = self.get_object()
        result = evaluate_pages([
            (p.page_no, p.raw_text, p.expected_text) for p in doc.pages.order_by("page_no")
        ])
        result.update({"id": str(doc.id), "filename": doc.filename})
        return Response(result)


def _csv_safe(value: str) -> str:
    # Formula guard for spreadsheet import: neutralize leading =,+,-,@,tab,CR.
    if value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


class DocumentExport(generics.RetrieveAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = DocumentSerializer

    def get_queryset(self):
        return Document.objects.filter(owner=self.request.user).prefetch_related("pages")

    def retrieve(self, request, *args, **kwargs):
        from django.http import HttpResponse, JsonResponse

        doc = self.get_object()
        fmt = request.query_params.get("as", "json")  # NOTE: `format` is reserved by DRF formatters
        from audit.models import log
        log(request, "export", f"{doc.pk} {fmt}")
        labels = request.query_params.get("labels", "") in ("1", "true", "yes")
        rows = [
            {
                "page_no": p.page_no,
                "status": p.status,
                "raw_text": p.raw_text,
                "edited_text": p.edited_text,
                "text": page_transcript_text(p),
                "label": f"--- Page {p.page_no} ---" if labels else "",
            }
            for p in doc.pages.all()
        ]
        if fmt == "csv":
            import csv
            import io

            buf = io.StringIO(newline="")
            w = csv.writer(buf)
            w.writerow(["page_no", "status", "raw_text", "edited_text", "text"])
            for r in rows:
                text = (r["label"] + "\n" if r["label"] else "") + r["text"]
                w.writerow([r["page_no"], r["status"], _csv_safe(r["raw_text"]), _csv_safe(r["edited_text"]), _csv_safe(text)])
            resp = HttpResponse(buf.getvalue(), content_type="text/csv")
            resp["Content-Disposition"] = f'attachment; filename="{doc.filename}-export.csv"'
            return resp
        if fmt == "txt":
            parts = [((r["label"] + "\n") if r["label"] else "") + r["text"] for r in rows]
            resp = HttpResponse("\n\n".join(parts), content_type="text/plain; charset=utf-8")
            resp["Content-Disposition"] = f'attachment; filename="{doc.filename}-export.txt"'
            return resp
        if fmt == "pdf":
            import re

            from .pdf_export import build_transcript_pdf

            pdf_bytes = build_transcript_pdf(doc)
            safe_base = re.sub(r"[^A-Za-z0-9_.-]+", "_", doc.filename or "transcript")[:120] or "transcript"
            resp = HttpResponse(pdf_bytes, content_type="application/pdf")
            resp["Content-Disposition"] = f'attachment; filename="{safe_base}-export.pdf"'
            return resp
        return JsonResponse({"id": str(doc.id), "filename": doc.filename, "pages": rows})
