"""In-process thread-safe circuit breaker for the Ollama LLM lane.

Prevents Ollama hangs/outages from piling up worker threads for 300s at a time.
"""
import os
import threading
import time


class OllamaCircuitBreaker:
    def __init__(self, fail_threshold: int | None = None, cooldown_s: float | None = None):
        self.fail_threshold = fail_threshold or int(os.environ.get("NBAI_OLLAMA_BREAKER_FAILS", "4") or 4)
        self.cooldown_s = cooldown_s or float(os.environ.get("NBAI_OLLAMA_BREAKER_COOLDOWN", "30") or 30)
        self._lock = threading.Lock()
        self._fails = 0
        self._open_until = 0.0
        self._probe_inflight = False

    def allow(self) -> bool:
        now = time.time()
        with self._lock:
            if now < self._open_until:
                return False
            if self._open_until != 0.0 and not self._probe_inflight:
                self._probe_inflight = True
                return True
            if self._open_until != 0.0 and self._probe_inflight:
                return False
            return True

    def record_success(self) -> None:
        with self._lock:
            self._fails = 0
            self._open_until = 0.0
            self._probe_inflight = False

    def record_failure(self) -> None:
        with self._lock:
            self._fails += 1
            self._probe_inflight = False
            if self._fails >= self.fail_threshold:
                self._open_until = time.time() + self.cooldown_s

    def state(self) -> str:
        with self._lock:
            return "open" if time.time() < self._open_until else "closed"
