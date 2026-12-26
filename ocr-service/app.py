"""OCR HTTP service. Same shape as ocr-api/openapi.yaml (internal use)."""
import io
import os
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse

from ocr.engine import DROP_SCORE, OcrEngine
from ocr.pipeline import DET_BOX_THRESH
from ocr import imageops

MODELS_DIR = Path(os.environ.get("MODELS_DIR", "../models"))

app = FastAPI(title="ocr-service")


@lru_cache(maxsize=1)
def get_engine() -> OcrEngine:
    return OcrEngine.open(MODELS_DIR)


@app.get("/health")
def health():
    try:
        ident = get_engine().identity()
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"models_unavailable: {e}")
    return {"status": "ok", "det_box_thresh": DET_BOX_THRESH, "drop_score": DROP_SCORE, "identity": ident}


@app.post("/ocr")
def ocr(image: UploadFile = File(...)):
    # Sync `def` -> runs in FastAPI's threadpool so heavy CPU inference never
    # blocks uvicorn's event loop (health checks & other users stay responsive).
    data = image.file.read()
    if not data:
        raise HTTPException(status_code=400, detail="empty_image")
    ctype = (image.content_type or "").lower()
    if ctype not in ("image/jpeg", "image/png", "application/octet-stream"):
        raise HTTPException(status_code=415, detail="unsupported_image_format")
    try:
        from PIL import Image as PilImage
        PilImage.open(io.BytesIO(data)).verify()
    except Exception:
        raise HTTPException(status_code=400, detail="image_unreadable")
    try:
        bgr = imageops.decode_apply_exif(data)
        if bgr.shape[0] * bgr.shape[1] > 120_000_000:
            raise HTTPException(status_code=413, detail="image_pixels_exceeded")
        result = get_engine().recognize(bgr)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"recognition_failed: {type(e).__name__}")
    raw = result["combinedText"]
    return JSONResponse({
        "outcome": "recognized" if raw else "no_text",
        "rawText": raw,
        "regions": result["regions"],
        "identity": result["identity"],
    })


@app.post("/ocr-line")
def ocr_line(image: UploadFile = File(...)):
    """Recognizer-only on an image that is already a single text-line crop."""
    data = image.file.read()
    if not data:
        raise HTTPException(status_code=400, detail="empty_image")
    try:
        from PIL import Image as PilImage
        PilImage.open(io.BytesIO(data)).verify()
    except Exception:
        raise HTTPException(status_code=400, detail="image_unreadable")
    try:
        bgr = imageops.decode_apply_exif(data)
        text, score = get_engine().recognize_line(bgr)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"recognition_failed: {type(e).__name__}")
    return JSONResponse({"outcome": "recognized" if text else "no_text", "rawText": text, "score": score})


@app.post("/ocr-reread")
def ocr_reread(image: UploadFile = File(...), before: str = Form(""), after: str = Form("")):
    """On-demand LLM/TrOCR re-read of one already-cropped region (L5/L6 lanes).

    Prefers the LLM (sentence-context opinion); falls back to TrOCR. 503 when
    neither lane is enabled."""
    data = image.file.read()
    if not data:
        raise HTTPException(status_code=400, detail="empty_image")
    try:
        from PIL import Image as PilImage
        PilImage.open(io.BytesIO(data)).verify()
    except Exception:
        raise HTTPException(status_code=400, detail="image_unreadable")
    engine = get_engine()
    if engine.llm is None and engine.htr is None:
        raise HTTPException(status_code=503, detail="no_reread_lane_enabled")
    bgr = imageops.decode_apply_exif(data)
    try:
        if engine.llm is not None:
            text = engine.llm.reread(bgr, before or "", after or "")
            return JSONResponse({"text": text, "source": "llm"})
        htr_text, htr_score = engine.htr.reread(bgr)
        return JSONResponse({"text": htr_text, "source": "htr", "score": htr_score})
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"reread_failed: {type(e).__name__}")


def main() -> None:
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8001")))


if __name__ == "__main__":
    main()
