"""Accuracy evaluation: CER/WER per page + aggregate, against ground truth.

CER = char edits / reference chars (code points, no normalization).
WER = word edits / reference words (whitespace tokenization).
A page without a reference is reported, never scored.
"""
import difflib


def _edit_counts(ref_seq, hyp_seq) -> int:
    edits = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ref_seq, hyp_seq).get_opcodes():
        if tag != "equal":
            edits += max(i2 - i1, j2 - j1)
    return edits


def cer(reference: str, hypothesis: str) -> dict:
    ref = reference or ""
    hyp = hypothesis or ""
    if not ref and not hyp:
        return {"edits": 0, "length": 0, "value": 0.0}
    edits = _edit_counts(list(ref), list(hyp))
    return {"edits": edits, "length": len(ref), "value": (edits / len(ref)) if ref else 1.0}


def wer(reference: str, hypothesis: str) -> dict:
    ref_words = (reference or "").split()
    hyp_words = (hypothesis or "").split()
    if not ref_words and not hyp_words:
        return {"edits": 0, "length": 0, "value": 0.0}
    edits = _edit_counts(ref_words, hyp_words)
    return {"edits": edits, "length": len(ref_words), "value": (edits / len(ref_words)) if ref_words else 1.0}


def evaluate_pages(pages) -> dict:
    """pages: iterable of (page_no, raw_text, expected_text)."""
    rows = []
    total_cer_edits = total_cer_len = 0
    total_wer_edits = total_wer_len = 0
    for page_no, raw, expected in pages:
        if not (expected or "").strip():
            rows.append({"page_no": page_no, "scored": False})
            continue
        c = cer(expected, raw or "")
        w = wer(expected, raw or "")
        total_cer_edits += c["edits"]
        total_cer_len += c["length"]
        total_wer_edits += w["edits"]
        total_wer_len += w["length"]
        rows.append({
            "page_no": page_no, "scored": True,
            "cer_edits": c["edits"], "cer_chars": c["length"], "cer": round(c["value"], 3),
            "wer_edits": w["edits"], "wer_words": w["length"], "wer": round(w["value"], 3),
        })
    scored = [r for r in rows if r["scored"]]
    worst = max(scored, key=lambda r: (r["cer"], r["wer"]), default=None)
    return {
        "pages": rows,
        "aggregate": {
            "pages_scored": len(scored),
            "cer_edits": total_cer_edits, "cer_chars": total_cer_len,
            "cer": round(total_cer_edits / total_cer_len, 3) if total_cer_len else 0.0,
            "wer_edits": total_wer_edits, "wer_words": total_wer_len,
            "wer": round(total_wer_edits / total_wer_len, 3) if total_wer_len else 0.0,
        },
        "worst_page": worst["page_no"] if worst else None,
    }
