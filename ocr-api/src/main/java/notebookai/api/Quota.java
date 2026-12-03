package notebookai.api;

import java.util.ArrayDeque;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.function.LongSupplier;

/**
 * Per-caller request quota, SEPARATE from engine admission: a sliding window counted per authenticated caller, checked before the request body is read.
 * One unit = one authenticated attempt on POST /v1/ocr that reaches the service while it is ready (every attempt counts, whatever its later outcome,
 * including a busy 503 or a rejected body, so a caller cannot probe the engine without being limited). Exhaustion answers 429 with Retry-After.
 *
 * <p>State is IN MEMORY, SINGLE-INSTANCE and RESET ON RESTART; it is not shared across replicas. It is bounded: at most {@code maxCallers} callers are
 * tracked (least recently used evicted first), each holding at most {@code limit} timestamps. {@code limit == 0} disables the quota.
 */
final class Quota {
    private final int limit;
    private final long windowMs;
    private final int maxCallers;
    private final LongSupplier clock;
    private final LinkedHashMap<String, ArrayDeque<Long>> callers;

    Quota(int limit, long windowMs, int maxCallers, LongSupplier clockMillis) {
        this.limit = limit;
        this.windowMs = windowMs;
        this.maxCallers = maxCallers;
        this.clock = clockMillis;
        this.callers = new LinkedHashMap<>(16, 0.75f, true) {
            @Override
            protected boolean removeEldestEntry(Map.Entry<String, ArrayDeque<Long>> eldest) {
                return size() > Quota.this.maxCallers;
            }
        };
    }

    static Quota disabled() {
        return new Quota(0, 60_000, 1, System::currentTimeMillis);
    }

    boolean enabled() { return limit > 0; }
    int limit() { return limit; }
    long windowMs() { return windowMs; }

    /** Consumes one unit for the caller or throws 429. */
    void consume(String callerId) throws ApiException {
        if (limit <= 0) {
            return;
        }
        long now = clock.getAsLong();
        synchronized (callers) {
            ArrayDeque<Long> q = callers.computeIfAbsent(callerId, k -> new ArrayDeque<>());
            while (!q.isEmpty() && q.peekFirst() <= now - windowMs) {
                q.pollFirst();
            }
            if (q.size() >= limit) {
                long wait = q.peekFirst() + windowMs - now;
                int seconds = (int) Math.max(1, (wait + 999) / 1000);
                throw new ApiException(429, "quota_exceeded", "Request quota exceeded; retry after the indicated time.", null, seconds, "quota");
            }
            q.addLast(now);
        }
    }

    /** Number of tracked callers (for tests and diagnostics). */
    int trackedCallers() {
        synchronized (callers) {
            return callers.size();
        }
    }
}
