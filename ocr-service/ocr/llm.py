"""L6 LLM/VLM last-resort re-read (WEB_PLAN §2b). Off unless NBAI_LLM_URL is set.

Safety/fallback lane only: it never mutates Raw OCR. Results land in
`llmText` region fields as suggestions for the review/spelling lanes. The
engine keeps working when Ollama is unreachable (per-region failure is
swallowed).

Config (env):
  NBAI_LLM_URL    e.g. http://127.0.0.1:11434  (presence enables the lane)
  NBAI_LLM_MODEL  e.g. qwen2.5-vl:7b  — pin by digest for production
  NBAI_LLM_MAX_LINES  max regions per page (default 4)
  NBAI_LLM_TIMEOUT_S  per request (default 120)
"""
import base64
import json
import os
import urllib.request


def _env_int(name: str, default: int) -> int:
    """int() from an env var that may be absent OR empty (compose passthrough)."""
    raw = os.environ.get(name, "")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default

from . import pipeline

SYSTEM_PROMPT = (
    "You transcribe handwriting. Transcribe the handwritten text in the image "
    "EXACTLY as written: preserve spelling, capitalization, punctuation and "
    "line breaks. Do not correct, complete, translate or explain anything. "
    "Use the neighboring lines given as context to resolve ambiguous strokes. "
    "If a word is partly illegible, output your best literal reading of it. "
    "Output ONLY the transcription, nothing else."
)


def build_prompt(context_before: str, context_after: str) -> str:
    parts = [SYSTEM_PROMPT]
    if context_before:
        parts.append(f"The line sits below this text: {context_before!r}")
    if context_after:
        parts.append(f"The line sits above this text: {context_after!r}")
    parts.append("Transcribe the image now.")
    return "\n".join(parts)


class LlmReread:
    def __init__(self, url: str, model: str, timeout: float):
        self.url = url.rstrip("/")
        self.model = model
        self.timeout = timeout

    @classmethod
    def from_env(cls):
        url = os.environ.get("NBAI_LLM_URL")
        if not url:
            return None
        try:
            timeout = float(os.environ.get("NBAI_LLM_TIMEOUT_S", "") or 120)
        except ValueError:
            timeout = 120.0
        return cls(
            url=url,
            model=os.environ.get("NBAI_LLM_MODEL", "moondream"),
            timeout=timeout,
        )

    def identity(self) -> str:
        return f"llm re-read: {self.model} @ {self.url} (suggestion lane only)"

    def reread(self, bgr, context_before: str = "", context_after: str = ""):
        """One line crop (BGR) -> transcribed text. Raises on transport failure.

        The crop is downscaled before upload: Qwen2.5-VL emits vision tokens
        proportional to image pixels, so a full-resolution crop costs ~1,300
        vision tokens of CPU prompt-eval per call. A ~768px crop keeps every
        stroke legible (the recognizer itself reads at 48px height) while
        cutting prompt cost ~5-7x."""
        import cv2
        h, w = bgr.shape[:2]
        cap = _env_int("NBAI_LLM_MAX_SIDE", 768)
        side = max(h, w)
        if side > cap:
            s = cap / side
            bgr = cv2.resize(bgr, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)
        ok, png = cv2.imencode(".png", bgr)
        if not ok:
            raise RuntimeError("L6 re-read: could not encode crop as PNG.")
        payload = {
            "model": self.model,
            "prompt": build_prompt(context_before, context_after),
            "images": [base64.b64encode(png.tobytes()).decode("ascii")],
            "stream": False,
            "options": {"temperature": 0.0, "num_predict": 64},
        }
        req = urllib.request.Request(
            f"{self.url}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        text = (body.get("response") or "").strip()
        return text
