"""OCR HTTP service. Same shape as ocr-api/openapi.yaml (internal use).

Day-1: backend may still call the Java sidecar; this service replaces it
once M0 parity passes (print exact, handwriting tracked, PDF delta in range).
"""
import os
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import JSONResponse

from ocr.pipeline import DET_BOX_THRESH, DROP_SCORE

MODELS_DIR = os.environ.get("MODELS_DIR", "../models")

app = FastAPI(title="ocr-service")


@app.get("/health")
def health():
    return {"status": "ok", "det_box_thresh": DET_BOX_THRESH, "drop_score": DROP_SCORE}


@app.post("/ocr")
async def ocr(image: UploadFile = File(...)):
    data = await image.read()
    if not data:
        raise HTTPException(status_code=400, detail="empty_image")
    ctype = (image.content_type or "").lower()
    if ctype not in ("image/jpeg", "image/png", "application/octet-stream"):
        raise HTTPException(status_code=415, detail="unsupported_image_format")
    # TODO M0: real DetPreprocess -> det ORT -> DbPostprocess -> crops ->
    # rec ORT -> CTC decode -> ReadingOrder. Must stay rule-for-rule with engine/.
    return JSONResponse({"outcome": "not_implemented", "rawText": "", "pages": []})


def main() -> None:
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8001")))


if __name__ == "__main__":
    main()
