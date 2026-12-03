package notebookai.api;

/** A request failure with the HTTP status and the stable machine-readable code that the API contract documents. Messages never contain client data. */
public final class ApiException extends Exception {
    private final int status;
    private final String code;
    private final String challenge;
    private final Integer retryAfterSeconds;
    private final String logReason;

    public ApiException(int status, String code, String message) {
        this(status, code, message, null, null, null);
    }

    public ApiException(int status, String code, String message, String challenge, Integer retryAfterSeconds) {
        this(status, code, message, challenge, retryAfterSeconds, null);
    }

    /** {@code logReason} is a short internal category for the server log only (never sent to the client, never client data). */
    public ApiException(int status, String code, String message, String challenge, Integer retryAfterSeconds, String logReason) {
        super(message, null, false, false);
        this.logReason = logReason;
        this.status = status;
        this.code = code;
        this.challenge = challenge;
        this.retryAfterSeconds = retryAfterSeconds;
    }

    public int status() { return status; }
    public String code() { return code; }
    public String challenge() { return challenge; }
    public Integer retryAfterSeconds() { return retryAfterSeconds; }
    public String logReason() { return logReason; }
}
