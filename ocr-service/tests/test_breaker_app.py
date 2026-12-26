"""Circuit breaker & non-blocking HTTP loop tests for ocr-service."""
import io
import threading
import time
import unittest
from unittest.mock import patch

from ocr.circuit import OllamaCircuitBreaker


class CircuitBreakerUnitTest(unittest.TestCase):
    def test_opens_after_threshold_and_single_half_open_probe(self):
        cb = OllamaCircuitBreaker(fail_threshold=3, cooldown_s=0.4)
        self.assertTrue(cb.allow())
        for _ in range(3):
            cb.record_failure()
        self.assertEqual(cb.state(), "open")
        self.assertFalse(cb.allow())

        time.sleep(0.45)  # cooldown over
        self.assertTrue(cb.allow())   # first probe allowed
        self.assertFalse(cb.allow())  # concurrent second call blocked while probe runs
        cb.record_success()           # probe succeeded -> breaker closes
        self.assertEqual(cb.state(), "closed")
        self.assertTrue(cb.allow())

    def test_failed_probe_reopens(self):
        cb = OllamaCircuitBreaker(fail_threshold=1, cooldown_s=0.2)
        cb.record_failure()
        self.assertFalse(cb.allow())
        time.sleep(0.25)
        self.assertTrue(cb.allow())
        cb.record_failure()
        self.assertFalse(cb.allow())


class NonBlockingAndTraceTest(unittest.TestCase):
    def test_trace_id_echoed_and_health_responds_during_slow_request(self):
        import numpy as np
        from fastapi.testclient import TestClient

        import app as app_mod

        client = TestClient(app_mod.app)
        fake_resp = type("R", (), {
            "text": "hello", "source": "llm"
        })

        fake_llm = type("L", (), {"reread": lambda self, *a, **k: (time.sleep(0.8), "slow ok")[1]})()
        fake_engine = type("E", (), {
            "llm": fake_llm, "htr": None,
            "identity": lambda self: "fake-engine-identity",
        })()

        # Valid tiny PNG bytes via PIL.
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (64, 32), (255, 255, 255)).save(buf, format="PNG")
        png = buf.getvalue()

        results = {}

        with patch.object(app_mod, "get_engine", return_value=fake_engine):
            def call_reread():
                r = client.post("/ocr-reread", files={"image": ("r.png", png, "image/png")}, headers={"X-Request-ID": "trace-ocr-123"})
                results["status"] = r.status_code
                results["tid"] = r.headers.get("x-request-id")

            t = threading.Thread(target=call_reread)
            t.start()
            time.sleep(0.15)  # let /ocr-reread get into slow blocking LLM call
            t_health0 = time.perf_counter()
            h = client.get("/health")
            h_ms = (time.perf_counter() - t_health0) * 1000
            t.join(timeout=5)

        # If event loop were blocked by sync OCR work, /health would stall ~650ms+.
        # With sync `def` endpoints running in threadpool, /health responds promptly.
        self.assertEqual(results["status"], 200)
        self.assertEqual(results["tid"], "trace-ocr-123")
        self.assertEqual(h.status_code, 200)
        self.assertLess(h_ms, 400, f"/health took {h_ms:.1f}ms during slow re-read")


if __name__ == "__main__":
    unittest.main()
