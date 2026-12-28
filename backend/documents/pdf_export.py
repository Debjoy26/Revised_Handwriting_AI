"""Clean, reading-order PDF export of a transcript document.

Design ("proper PDF style, exact ordered OCR"):
- One PDF section per OCR page (pages ordered by page_no, matching the app).
- Each OCR page starts on its own PDF sheet with a header naming the original
  page number — so a reader can match transcript output 1:1 to handwritten pages.
- Text is taken from `edited_text or raw_text` (which is OCR reading order after
  order.group + any exact-region user replacements/additions). Lines and breaks
  are preserved verbatim and wrapped to fit page width — never clipped.
- If a single handwritten page is longer than one PDF sheet, it flows onto a
  clearly labelled "(continued)" sheet rather than overflowing or truncating.
- Headers (filename + source page label) and footers (export date + 'Page k of N')
  are stamped cleanly; non-Latin-1 glyphs degrade safely instead of crashing.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pymupdf

PAGE_W, PAGE_H = 595.0, 842.0  # A4 in points
MARGIN_L = 54.0
MARGIN_R = 54.0
BODY_TOP = 96.0
BODY_BOTTOM = 776.0
FOOTER_Y = 812.0
BODY_SIZE = 11.0
LINE_H = 15.5
MAX_W = PAGE_W - MARGIN_L - MARGIN_R


def _safe_text(s: str) -> str:
    """Built-in PDF Type-1 fonts cover Latin-1; replace anything outside cleanly."""
    return (s or "").encode("latin-1", "replace").decode("latin-1")


def _wrap_line(line: str, max_w: float, fontname: str = "helv", fontsize: float = BODY_SIZE) -> list[str]:
    if not line:
        return [""]
    out: list[str] = []
    cur = ""
    for word in line.split(" "):
        cand = word if not cur else cur + " " + word
        if pymupdf.get_text_length(_safe_text(cand), fontname=fontname, fontsize=fontsize) <= max_w:
            cur = cand
        else:
            if cur:
                out.append(cur)
            # Very long single token (URL/unbroken run): hard-wrap by characters.
            if pymupdf.get_text_length(_safe_text(word), fontname=fontname, fontsize=fontsize) > max_w:
                piece = ""
                for ch in word:
                    if pymupdf.get_text_length(_safe_text(piece + ch), fontname=fontname, fontsize=fontsize) <= max_w:
                        piece += ch
                    else:
                        out.append(piece)
                        piece = ch
                cur = piece
            else:
                cur = word
    out.append(cur)
    return out


def build_transcript_pdf(doc) -> bytes:
    """Build PDF bytes for `doc` (pages prefetched or ordered by page_no)."""
    pages = sorted(list(doc.pages.all()), key=lambda p: p.page_no)
    export_date = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    fname = _safe_text(doc.filename or "document")
    out = pymupdf.open()

    def new_sheet(title: str):
        page = out.new_page(width=PAGE_W, height=PAGE_H)
        page.insert_text(
            (MARGIN_L, 44), title,
            fontname="hebo", fontsize=12, color=(0.12, 0.14, 0.18),
        )
        page.draw_line((MARGIN_L, 56), (PAGE_W - MARGIN_R, 56), color=(0.8, 0.8, 0.8), width=0.6)
        return page

    for p in pages:
        from .region_ignore import page_transcript_text
        text = page_transcript_text(p)
        lines: list[str] = []
        for raw_line in str(text).splitlines() or [""]:
            lines.extend(_wrap_line(raw_line.rstrip(), MAX_W))

        title = f"{fname} — Page {p.page_no}"
        sheet = new_sheet(_safe_text(title))
        y = BODY_TOP
        for ln in lines:
            if y + LINE_H > BODY_BOTTOM:
                sheet = new_sheet(_safe_text(f"{fname} — Page {p.page_no} (continued)"))
                y = BODY_TOP
            if ln:
                sheet.insert_text(
                    (MARGIN_L, y + BODY_SIZE), _safe_text(ln),
                    fontname="helv", fontsize=BODY_SIZE, color=(0.05, 0.05, 0.05),
                )
            y += LINE_H

    if out.page_count == 0:
        new_sheet(_safe_text(f"{fname} — Page 1 (empty)"))

    total = out.page_count
    for i, sheet in enumerate(out):
        sheet.draw_line((MARGIN_L, FOOTER_Y - 14), (PAGE_W - MARGIN_R, FOOTER_Y - 14), color=(0.85, 0.85, 0.85), width=0.5)
        footer_l = f"Exported {export_date}"
        footer_r = f"PDF page {i + 1} of {total}"
        rw = pymupdf.get_text_length(footer_r, fontname="helv", fontsize=8.5)
        sheet.insert_text((MARGIN_L, FOOTER_Y), footer_l, fontname="helv", fontsize=8.5, color=(0.4, 0.4, 0.4))
        sheet.insert_text((PAGE_W - MARGIN_R - rw, FOOTER_Y), footer_r, fontname="helv", fontsize=8.5, color=(0.4, 0.4, 0.4))

    data = out.tobytes(garbage=3, deflate=True)
    out.close()
    return data
