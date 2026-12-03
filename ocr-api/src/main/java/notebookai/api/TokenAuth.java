package notebookai.api;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;

/** The single development/staging bearer credential, read from a runtime-mounted file. Fails closed: no file, no valid token, no server. */
final class TokenAuth implements Authenticator {
    static final int MIN_LENGTH = 24;
    private final byte[] expectedDigest;

    private TokenAuth(byte[] token) {
        this.expectedDigest = sha256(token);
    }

    static TokenAuth fromFile(Path file) throws IOException {
        String raw;
        try {
            raw = new String(Files.readAllBytes(file), StandardCharsets.UTF_8);
        } catch (IOException e) {
            throw new IOException("token file is missing or unreadable");
        }
        String token = raw.strip();
        if (token.length() < MIN_LENGTH || !token.chars().allMatch(c -> c > 0x20 && c < 0x7f)) {
            throw new IOException("token file must hold one printable-ASCII token of at least " + MIN_LENGTH + " characters");
        }
        return new TokenAuth(token.getBytes(StandardCharsets.US_ASCII));
    }

    @Override
    public Caller authenticate(String header) throws ApiException {
        String token = Authenticator.bearer(header);
        if (header == null) {
            throw Authenticator.missing();
        }
        if (!matches(token)) {
            throw Authenticator.invalid("staging_token_mismatch");
        }
        return new Caller("staging");
    }

    /** Constant-time comparison of digests; the token is never logged or returned. */
    boolean matches(String presented) {
        return presented != null && MessageDigest.isEqual(expectedDigest, sha256(presented.getBytes(StandardCharsets.UTF_8)));
    }

    private static byte[] sha256(byte[] b) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(b);
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
}
