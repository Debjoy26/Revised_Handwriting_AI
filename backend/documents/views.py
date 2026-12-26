"""Documents API: upload whole PDF or many images, poll status, edit copy.

Raw OCR is immutable. PATCH may only write edited_text.
"""
import pymupdf  # PyMuPDF (note: `import fitz` is deprecated upstream)
from django.conf import settings
from django.contrib.auth.models import User
from rest_framework import generics, permissions, serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from config.throttling import OcrQuotaThrottle, WriteThrottle
from .models import Document, Page
from .worker import enqueue_document


class PageSerializer(serializers.ModelSerializer):
    class Meta:
        model = Page
        fields = ["id", "page_no", "image", "raw_text", "edited_text", "status", "prep", "regions", "expected_text"]
        read_only_fields = ["id", "page_no", "image", "raw_text", "status", "prep", "regions"]


class DocumentSerializer(serializers.ModelSerializer):
    pages = PageSerializer(many=True, read_only=True)
    combined_text = serializers.SerializerMethodField()

    class Meta:
        model = Document
        fields = ["id", "filename", "kind", "status", "error", "pages", "combined_text"]
        read_only_fields = ["id", "filename", "kind", "status", "error"]

    def get_combined_text(self, obj: Document) -> str:
        return "\n\n".join(p.edited_text or p.raw_text for p in obj.pages.all())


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

    def get_queryset(self):
        return Document.objects.filter(owner=self.request.user).prefetch_related("pages")

    def create(self, request, *args, **kwargs):
        self._skipped: list = []
        resp = super().create(request, *args, **kwargs)
        if self._skipped:
            resp.data["skipped"] = self._skipped
        from audit.models import log
        log(request, "document_created", f'{resp.data.get("id")} {resp.data.get("filename", "")}')
        return resp

    def perform_create(self, serializer):
        files = self.request.FILES.getlist("files")
        if not files:
            raise serializers.ValidationError("no files uploaded")
        first = files[0]
        is_pdf = first.name.lower().endswith(".pdf") or first.content_type == "application/pdf"
        kind = "pdf" if (is_pdf and len(files) == 1) else "images"
        if kind == "pdf":
            data = first.read()
            if len(data) > settings.MAX_PDF_BYTES:
                raise serializers.ValidationError("PDF too large")
            doc = serializer.save(owner=self.request.user, filename=first.name, kind=kind)
            try:
                self._ingest_pdf_bytes(doc, data)
            except ValueError as e:
                doc.status, doc.error = "failed", str(e)
                doc.save(update_fields=["status", "error"])
                raise serializers.ValidationError(str(e))
            enqueue_document(doc.pk)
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
        page.save(update_fields=["edited_text", "edited_dirty"])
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


def _box_of(reg: dict) -> list:
    b = reg.get("box")
    if isinstance(b, list) and len(b) == 4:
        return [float(v) for v in b]
    poly = reg.get("polygon") or []
    xs = [float(p[0]) for p in poly] or [0.0]
    ys = [float(p[1]) for p in poly] or [0.0]
    return [min(xs), min(ys), max(xs), max(ys)]


def _insert_region_index(regions: list, x0: float, y0: float, x1: float, y1: float) -> int:
    """Spatial reading-order index for a new box (top-to-bottom lines, left-to-right within a line)."""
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


class PageRegionAdd(APIView):
    """Add OCR-missed area(s) as real regions WITHOUT cropping away the rest of the page.

    kind='line': recognizer-only (/ocr-line) on the drawn rectangle — bypasses the
    detector and never drops low-score text, so a missed line is still read.
    kind='selection': det+rec (/ocr) on the area, adding each detected box at its
    own offset polygon; falls back to /ocr-line when detection finds nothing.

    New regions are inserted in spatial reading order in page.regions and their
    text is inserted at the matching position in edited_text. page.raw_text stays
    immutable. Because they are real regions, spelling, exact-region replace, and
    Re-read with AI work on them immediately.
    """

    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [OcrQuotaThrottle]

    def post(self, request, *args, **kwargs):
        import io

        import requests
        from django.conf import settings
        from django.db import transaction
        from PIL import Image as PilImage

        from .worker import _manual_reread_busy
        from .working_image import render

        try:
            page = Page.objects.filter(document__owner=request.user, pk=kwargs["pk"]).get()
        except Page.DoesNotExist:
            return Response({"detail": "not found"}, status=404)
        try:
            rx0, ry0, rx1, ry1 = (int(v) for v in request.data.get("rect", []))
        except (TypeError, ValueError):
            raise serializers.ValidationError("rect must be [x0,y0,x1,y1]")
        kind = request.data.get("kind", "line")
        if kind not in ("line", "selection"):
            raise serializers.ValidationError("kind must be line|selection")
        try:
            caret = int(request.data["caret"]) if request.data.get("caret") is not None else None
        except (TypeError, ValueError):
            caret = None

        with page.image.open("rb") as f:
            data = f.read()
        try:
            png, ww, wh = render(data, page.prep or {})
        except ValueError as e:
            raise serializers.ValidationError(str(e))
        x0, y0 = max(rx0, 0), max(ry0, 0)
        x1, y1 = min(rx1, ww), min(ry1, wh)
        if x1 - x0 < 8 or y1 - y0 < 8:
            raise serializers.ValidationError("rect too small")
        img = PilImage.open(io.BytesIO(png)).crop((x0, y0, x1, y1))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        crop_bytes = buf.getvalue()

        base_url = settings.OCR_SERVICE_URL.rstrip("/")

        def post_ocr(endpoint: str, timeout: int):
            _manual_reread_busy.set()  # manual action: background pass yields
            try:
                return requests.post(
                    base_url + endpoint,
                    files={"image": ("rect.png", crop_bytes, "image/png")},
                    timeout=timeout,
                )
            finally:
                _manual_reread_busy.clear()

        try:
            if kind == "line":
                r = post_ocr("/ocr-line", 180)
                r.raise_for_status()
                body = r.json()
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
                r = post_ocr("/ocr", 300)
                r.raise_for_status()
                body = r.json()
                sub = body.get("regions") or []
                if sub:
                    candidates = []
                    for s in sub:
                        poly = [[float(px) + x0, float(py) + y0] for px, py in s.get("polygon", [])]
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
                else:
                    candidates = []
                if not candidates:
                    # Detector missed even inside the drawn area: recognizer-only fallback.
                    r2 = post_ocr("/ocr-line", 180)
                    r2.raise_for_status()
                    b2 = r2.json()
                    candidates = [{
                        "polygon": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
                        "box": [x0, y0, x1, y1],
                        "text": b2.get("rawText", ""),
                        "detScore": 1.0,
                        "recScore": float(b2.get("score", 0.0) or 0.0),
                        "lowConfidence": False,
                        "manual": True,
                    }]
        except requests.RequestException as e:
            return Response({"detail": f"recognizer unavailable: {e}"}, status=503)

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

            update_fields = ["regions"]
            p.regions = regions
            if added_indices:
                p.edited_text = cur_text
                p.edited_dirty = True
                update_fields += ["edited_text", "edited_dirty"]
            Page.objects.filter(pk=p.pk).update(**{k: getattr(p, k) for k in update_fields})

        return Response({
            "indices": added_indices,
            "index": added_indices[0] if added_indices else None,
            "regions": regions,
            "edited_text": cur_text,
            "count": len(added_indices),
        })


class PageRegionReread(APIView):
    """On-demand LLM/TrOCR re-read of one stored region (manual, quota-bounded).

    Crops the working image exactly like the region thumbnail, asks
    ocr-service /ocr-reread (LLM preferred, TrOCR fallback) with the
    neighboring raw texts as context, and stores the opinion as
    regions[idx].llmText — a suggestion only; raw text stays immutable."""

    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [OcrQuotaThrottle]

    def get_queryset(self):
        return Page.objects.filter(document__owner=self.request.user)

    def post(self, request, *args, **kwargs):
        import io

        import requests
        from django.conf import settings

        from .models import Page
        from .working_image import crop_polygon, render

        # APIView has no get_object(): owner-scoped lookup is explicit here.
        try:
            page = Page.objects.filter(document__owner=request.user, pk=kwargs["pk"]).get()
        except Page.DoesNotExist:
            return Response({"detail": "not found"}, status=404)
        try:
            idx = int(kwargs.get("idx", -1))
            poly = (page.regions or [])[idx]["polygon"]
        except (IndexError, KeyError, TypeError, ValueError):
            return Response({"detail": "no such region"}, status=404)
        with page.image.open("rb") as f:
            data = f.read()
        try:
            png, _, _ = render(data, page.prep or {})
            crop = crop_polygon(png, poly)
        except Exception as e:  # any page-level quirk surfaces in the UI, not as a bare 500
            return Response({"detail": f"crop failed: {type(e).__name__}: {e}"}, status=502)
        regions = page.regions or []
        before = regions[idx - 1].get("text", "") if idx > 0 else ""
        after = regions[idx + 1].get("text", "") if idx + 1 < len(regions) else ""
        try:
            from .worker import _manual_reread_busy

            _manual_reread_busy.set()  # background pass pauses for this manual re-read
            try:
                r = requests.post(
                    settings.OCR_SERVICE_URL.rstrip("/") + "/ocr-reread",
                    files={"image": ("region.png", crop, "image/png")},
                    data={"before": before, "after": after},
                    timeout=300,
                )
            finally:
                _manual_reread_busy.clear()
        except requests.RequestException:
            return Response({"detail": "re-read service unavailable"}, status=503)
        if r.status_code == 503:
            return Response({"detail": "no re-read lane enabled on the OCR service"}, status=503)
        if r.status_code >= 400:
            # Surface the OCR service's own reason (timeout, LLM failure…)
            # instead of leaking an unhandled 500.
            try:
                detail = r.json().get("detail", f"re-read failed ({r.status_code})")
            except ValueError:
                detail = f"re-read failed ({r.status_code})"
            return Response({"detail": detail}, status=502)
        body = r.json()
        from .worker import store_region_llm

        updated = store_region_llm(page.pk, idx, body.get("text", ""), body.get("source", "llm"))
        if updated is None:
            return Response({"detail": "page or region no longer exists"}, status=409)
        return Response({"index": idx, "region": updated})


class PageRecognize(generics.CreateAPIView):
    """Targeted re-read of a rect (working-image px): selection (det+rec) or line (rec-only)."""

    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [OcrQuotaThrottle]

    def get_queryset(self):
        return Page.objects.filter(document__owner=self.request.user)

    def post(self, request, *args, **kwargs):
        import io

        import requests
        from django.conf import settings
        from PIL import Image as PilImage

        from .working_image import render

        page = self.get_object()
        try:
            x0, y0, x1, y1 = (int(v) for v in request.data.get("rect", []))
        except (TypeError, ValueError):
            raise serializers.ValidationError("rect must be [x0,y0,x1,y1]")
        kind = request.data.get("kind", "selection")
        if kind not in ("selection", "line"):
            raise serializers.ValidationError("kind must be selection|line")
        with page.image.open("rb") as f:
            data = f.read()
        try:
            png, ww, wh = render(data, page.prep or {})
        except ValueError as e:
            raise serializers.ValidationError(str(e))
        x0, y0 = max(x0, 0), max(y0, 0)
        x1, y1 = min(x1, ww), min(y1, wh)
        if x1 - x0 < 8 or y1 - y0 < 8:
            raise serializers.ValidationError("rect too small")
        img = PilImage.open(io.BytesIO(png)).crop((x0, y0, x1, y1))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        endpoint = "/ocr-line" if kind == "line" else "/ocr"
        try:
            r = requests.post(
                settings.OCR_SERVICE_URL.rstrip("/") + endpoint,
                files={"image": ("sel.png", buf.getvalue(), "image/png")},
                timeout=180,
            )
            r.raise_for_status()
        except requests.RequestException as e:
            raise serializers.ValidationError(f"recognizer unavailable: {e}")
        body = r.json()
        if kind == "line":
            return Response({"text": body.get("rawText", ""), "score": body.get("score", 0.0)})
        regs = body.get("regions", [])
        return Response({
            "text": body.get("rawText", ""),
            "regions": regs,
            "score": regs[0].get("recScore", 0.0) if regs else 0.0,
        })


class IdentityView(APIView):
    """Build identity line: engine identity from ocr-service (status line parity)."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        import requests
        from django.conf import settings

        try:
            r = requests.get(settings.OCR_SERVICE_URL.rstrip("/") + "/health", timeout=10)
            ident = r.json().get("identity", "?") if r.ok else "ocr unavailable"
        except requests.RequestException:
            ident = "ocr unavailable"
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
                "text": p.edited_text or p.raw_text,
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
        return JsonResponse({"id": str(doc.id), "filename": doc.filename, "pages": rows})
