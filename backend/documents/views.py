"""Documents API: upload whole PDF or many images, poll status, edit copy.

Raw OCR is immutable. PATCH may only write edited_text.
"""
import pymupdf  # PyMuPDF (note: `import fitz` is deprecated upstream)
from django.conf import settings
from django.contrib.auth.models import User
from rest_framework import generics, permissions, serializers

from .models import Document, Page
from .worker import enqueue_document


class PageSerializer(serializers.ModelSerializer):
    class Meta:
        model = Page
        fields = ["id", "page_no", "image", "raw_text", "edited_text", "status"]
        read_only_fields = ["id", "page_no", "image", "raw_text", "status"]


class DocumentSerializer(serializers.ModelSerializer):
    pages = PageSerializer(many=True, read_only=True)
    combined_text = serializers.SerializerMethodField()

    class Meta:
        model = Document
        fields = ["id", "filename", "kind", "status", "error", "pages", "combined_text"]
        read_only_fields = ["id", "filename", "kind", "status", "error"]

    def get_combined_text(self, obj: Document) -> str:
        return "\n".join(p.edited_text or p.raw_text for p in obj.pages.all())


def _reject_encrypted(doc: "pymupdf.Document") -> None:
    if doc.needs_pass or doc.is_encrypted:
        raise ValueError("encrypted PDFs are rejected")
    if doc.embfile_names():
        raise ValueError("PDFs with embedded files are rejected")


class DocumentListCreate(generics.ListCreateAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = DocumentSerializer

    def get_queryset(self):
        return Document.objects.filter(owner=self.request.user).prefetch_related("pages")

    def perform_create(self, serializer):
        files = self.request.FILES.getlist("files")
        if not files:
            raise serializers.ValidationError("no files uploaded")
        first = files[0]
        is_pdf = first.name.lower().endswith(".pdf") or first.content_type == "application/pdf"
        kind = "pdf" if (is_pdf and len(files) == 1) else "images"
        if is_pdf:
            if first.size > settings.MAX_PDF_BYTES:
                raise serializers.ValidationError("PDF too large")
        for f in files if not is_pdf else []:
            if f.size > settings.MAX_IMAGE_BYTES:
                raise serializers.ValidationError(f"image too large: {f.name}")
        doc = serializer.save(owner=self.request.user, filename=first.name, kind=kind)
        try:
            if kind == "pdf":
                self._ingest_pdf(doc, first)
            else:
                self._ingest_images(doc, files)
        except ValueError as e:
            doc.status, doc.error = "failed", str(e)
            doc.save(update_fields=["status", "error"])
            raise serializers.ValidationError(str(e))
        enqueue_document(doc.pk)

    def _ingest_images(self, doc: Document, files) -> None:
        from django.core.files.base import ContentFile
        for i, f in enumerate(files, start=1):
            page = Page(document=doc, page_no=i, status="queued")
            page.image.save(f.name, ContentFile(f.read()))
            page.save()

    def _ingest_pdf(self, doc: Document, uploaded) -> None:
        from django.core.files.base import ContentFile
        data = uploaded.read()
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


class DocumentDelete(generics.DestroyAPIView):
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Document.objects.filter(owner=self.request.user)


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
        rows = [
            {
                "page_no": p.page_no,
                "status": p.status,
                "raw_text": p.raw_text,
                "edited_text": p.edited_text,
                "text": p.edited_text or p.raw_text,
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
                w.writerow([r["page_no"], r["status"]] + [_csv_safe(r[k]) for k in ("raw_text", "edited_text", "text")])
            resp = HttpResponse(buf.getvalue(), content_type="text/csv")
            resp["Content-Disposition"] = f'attachment; filename="{doc.filename}-export.csv"'
            return resp
        return JsonResponse({"id": str(doc.id), "filename": doc.filename, "pages": rows})
