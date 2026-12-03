package notebookai.api;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;

/** The authenticated caller. {@code id} is derived ONLY from validated credentials (JWT issuer + subject), never from a request header. */
record Caller(String id) {
    /** Short pseudonymous label for logs (first 8 hex characters of SHA-256 of the id); the id itself is never logged. */
    String logLabel() {
        try {
            byte[] h = MessageDigest.getInstance("SHA-256").digest(id.getBytes(StandardCharsets.UTF_8));
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < 4; i++) {
                sb.append(String.format("%02x", h[i]));
            }
            return sb.toString();
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
}
