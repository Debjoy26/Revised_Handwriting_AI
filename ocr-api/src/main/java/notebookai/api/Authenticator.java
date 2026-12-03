package notebookai.api;

/** Validates the {@code Authorization} header of a request and returns the caller. Implementations fail closed. */
interface Authenticator {
    String CHALLENGE = "Bearer realm=\"notebook-ai\"";
    String CHALLENGE_INVALID = "Bearer realm=\"notebook-ai\", error=\"invalid_token\"";

    /** @throws ApiException 401 (missing/invalid credential), 403 (insufficient scope) or 503 (key material unavailable) */
    Caller authenticate(String authorizationHeader) throws ApiException;

    /** The credential after the case-insensitive {@code Bearer } scheme, or null. */
    static String bearer(String header) {
        if (header == null || !header.regionMatches(true, 0, "Bearer ", 0, 7)) {
            return null;
        }
        String t = header.substring(7).trim();
        return t.isEmpty() ? null : t;
    }

    static ApiException missing() {
        return new ApiException(401, "unauthorized", "A bearer credential is required.", CHALLENGE, null);
    }

    static ApiException invalid(String reason) {
        return new ApiException(401, "unauthorized", "The bearer credential is not valid.", CHALLENGE_INVALID, null, reason);
    }
}
