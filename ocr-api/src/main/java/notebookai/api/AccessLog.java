package notebookai.api;

/** One line per request: server request id, route label, status, elapsed time and the sanitized error code. Never headers, bodies, file names, text or paths. */
final class AccessLog {
    private AccessLog() {}

    static void request(String requestId, String method, String route, int status, long millis, String code) {
        request(requestId, method, route, status, millis, code, "");
    }

    /** {@code extra} holds only server-side categories ({@code reason=...}) and a pseudonymous {@code caller=<8 hex>} label. */
    static synchronized void request(String requestId, String method, String route, int status, long millis, String code, String extra) {
        System.out.println(java.time.Instant.now() + " req=" + requestId + " " + method + " " + route + " status=" + status + " ms=" + millis + (code == null ? "" : " code=" + code) + extra);
    }

    static synchronized void event(String message) {
        System.out.println(java.time.Instant.now() + " " + message);
    }
}
