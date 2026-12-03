package notebookai.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import org.junit.jupiter.api.Test;

class QuotaTest {
    @Test
    void callersAreIsolatedAndTheWindowRecovers() throws Exception {
        AtomicLong now = new AtomicLong(1_000_000);
        Quota q = new Quota(3, 60_000, 100, now::get);
        for (int i = 0; i < 3; i++) {
            q.consume("a");
            now.addAndGet(1_000);
        }
        ApiException e = assertThrows(ApiException.class, () -> q.consume("a"));
        assertEquals(429, e.status());
        assertEquals("quota_exceeded", e.code());
        assertEquals(57, e.retryAfterSeconds(), "waits until the oldest unit leaves the window");
        q.consume("b"); // another caller is unaffected
        now.addAndGet(57_000);
        q.consume("a"); // first unit expired
        assertThrows(ApiException.class, () -> { q.consume("a"); q.consume("a"); q.consume("a"); });
        now.addAndGet(61_000);
        for (int i = 0; i < 3; i++) {
            q.consume("a"); // fully recovered
        }
    }

    @Test
    void rejectedAttemptsDoNotConsumeUnitsAndDisabledQuotaNeverLimits() throws Exception {
        AtomicLong now = new AtomicLong(0);
        Quota q = new Quota(2, 10_000, 10, now::get);
        q.consume("a");
        q.consume("a");
        for (int i = 0; i < 50; i++) {
            assertThrows(ApiException.class, () -> q.consume("a"));
        }
        now.addAndGet(10_001);
        q.consume("a"); // hammering while limited did not extend the penalty
        Quota off = Quota.disabled();
        for (int i = 0; i < 1000; i++) {
            off.consume("x");
        }
    }

    @Test
    void stateIsBoundedByLeastRecentlyUsedEviction() throws Exception {
        Quota q = new Quota(5, 60_000, 50, System::currentTimeMillis);
        for (int i = 0; i < 5_000; i++) {
            q.consume("caller-" + i);
        }
        assertTrue(q.trackedCallers() <= 50, "tracked " + q.trackedCallers());
    }

    @Test
    void concurrentRequestsOfOneCallerNeverExceedTheLimit() throws Exception {
        Quota q = new Quota(10, 60_000, 100, System::currentTimeMillis);
        ExecutorService pool = Executors.newFixedThreadPool(32);
        AtomicInteger ok = new AtomicInteger();
        AtomicInteger limited = new AtomicInteger();
        CountDownLatch go = new CountDownLatch(1);
        List<Future<?>> fs = new ArrayList<>();
        for (int i = 0; i < 200; i++) {
            fs.add(pool.submit(() -> {
                go.await();
                try {
                    q.consume("same");
                    ok.incrementAndGet();
                } catch (ApiException e) {
                    limited.incrementAndGet();
                }
                return null;
            }));
        }
        go.countDown();
        for (Future<?> f : fs) {
            f.get();
        }
        pool.shutdown();
        assertEquals(10, ok.get());
        assertEquals(190, limited.get());
    }
}
