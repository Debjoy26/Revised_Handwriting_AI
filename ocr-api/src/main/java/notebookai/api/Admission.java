package notebookai.api;

import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

/** The single inference slot: non-blocking acquisition (no waiting queue), idempotent release, and a drain used at shutdown. */
final class Admission {
    private final Semaphore slot = new Semaphore(1);

    /** @return a permit, or null when the slot is occupied */
    Permit tryAcquire() {
        return slot.tryAcquire() ? new Permit() : null;
    }

    boolean occupied() {
        return slot.availablePermits() == 0;
    }

    /** Waits for the running work to finish and then keeps the slot for good, so nothing else can start. */
    boolean drain(long millis) throws InterruptedException {
        return slot.tryAcquire(millis, TimeUnit.MILLISECONDS);
    }

    final class Permit {
        private final AtomicBoolean released = new AtomicBoolean();
        private volatile boolean handedOff;

        /** After this call the inference task owns the permit and the request thread must not release it. */
        void handOff() { handedOff = true; }
        boolean handedOff() { return handedOff; }

        void release() {
            if (released.compareAndSet(false, true)) {
                slot.release();
            }
        }
    }
}
