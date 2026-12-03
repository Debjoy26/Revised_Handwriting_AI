package notebookai.api;

import java.util.concurrent.atomic.AtomicReference;

/**
 * Owns the engine session and its readiness state. The engine is loaded in a background thread so liveness answers immediately; a failed load is
 * terminal (OCR stays unavailable until the process is restarted with valid models): there is no retry and no fallback to other assets.
 */
final class EngineHost {
    enum State { INITIALIZING, READY, FAILED, SHUTTING_DOWN }

    interface Factory {
        Recognizer open() throws Exception;
    }

    private final AtomicReference<State> state = new AtomicReference<>(State.INITIALIZING);
    private volatile Recognizer recognizer;

    void start(Factory factory, java.util.function.Consumer<String> log) {
        Thread t = new Thread(() -> {
            try {
                Recognizer r = factory.open();
                recognizer = r;
                if (state.compareAndSet(State.INITIALIZING, State.READY)) {
                    log.accept("engine ready");
                } else {
                    r.close(); // shutdown began while loading
                }
            } catch (Exception | LinkageError e) {
                state.compareAndSet(State.INITIALIZING, State.FAILED);
                String why = e instanceof notebookai.ocr.OcrException ? e.getMessage() : e.getClass().getSimpleName();
                log.accept("engine initialization failed, OCR unavailable until restart: " + why);
            }
        }, "nbai-engine-init");
        t.setDaemon(true);
        t.start();
    }

    State state() { return state.get(); }
    boolean ready() { return state.get() == State.READY; }
    Recognizer recognizer() { return recognizer; }

    void beginShutdown() { state.set(State.SHUTTING_DOWN); }

    /** Closes the engine. The caller must already hold the drained slot: an engine in use is never closed. */
    void closeEngine() {
        Recognizer r = recognizer;
        recognizer = null;
        if (r != null) {
            r.close();
        }
    }
}
