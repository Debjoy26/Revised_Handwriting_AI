package notebookai.api;

import com.nimbusds.jose.JOSEException;
import com.nimbusds.jose.JOSEObjectType;
import com.nimbusds.jose.JWSAlgorithm;
import com.nimbusds.jose.jwk.JWKSet;
import com.nimbusds.jose.jwk.source.JWKSource;
import com.nimbusds.jose.proc.BadJOSEException;
import com.nimbusds.jose.proc.JWSVerificationKeySelector;
import com.nimbusds.jose.proc.SecurityContext;
import com.nimbusds.jose.util.JSONObjectUtils;
import com.nimbusds.jwt.JWTClaimsSet;
import com.nimbusds.jwt.SignedJWT;
import com.nimbusds.jwt.proc.BadJWTException;
import com.nimbusds.jwt.proc.ConfigurableJWTProcessor;
import com.nimbusds.jwt.proc.DefaultJWTClaimsVerifier;
import com.nimbusds.jwt.proc.DefaultJWTProcessor;
import java.io.IOException;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.text.ParseException;
import java.util.Map;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.function.LongSupplier;

/**
 * Production-style access-token validation (OAuth2 JWT access tokens, e.g. from an OIDC provider after Authorization Code + PKCE). The signature,
 * issuer, audience, expiry/not-before and required claims are checked by the Nimbus JOSE library; this class only configures it and checks the scope.
 *
 * <ul>
 *   <li>Algorithms: RS256 and ES256 only (no {@code none}, no HMAC). A {@code kid} is required and must be present in the key set.
 *   <li>Keys come from a LOCAL snapshot file, because the API container has no outbound network and does no discovery or live refresh.
 *       <b>Snapshot contract</b> (one file, replaced atomically by the trusted local publisher): a JWK Set JSON object with the public keys under {@code keys}
 *       plus the top-level member {@code refreshed_at} (integer, Unix seconds) = when the publisher last SUCCESSFULLY obtained and validated the provider's key set.
 *       Keys and freshness therefore always arrive together as one consistent snapshot.
 *   <li><b>Identity vs freshness.</b> The file is re-read (bounded to {@value #MAX_FILE_BYTES} bytes) at most every {@code reloadSec}; a change is detected by the SHA-256 of
 *       the content, never by mtime or size. A candidate is parsed and validated completely before it replaces the active snapshot as a WHOLE (nothing is merged back).
 *       Freshness is the snapshot's own {@code refreshed_at}: re-reading, touching or restarting against the same snapshot never renews it, while a successful publication
 *       with unchanged keys (newer {@code refreshed_at}) does. An invalid, unreadable, over-sized or future-dated replacement is ignored and does not extend the deadline.
 *   <li><b>Fail closed.</b> Freshness is finite ({@code maxAgeSec > 0}): once {@code now - refreshed_at} exceeds it, every request gets 503 {@code auth_keys_stale} until a fresh valid
 *       snapshot is published. A {@code refreshed_at} more than {@code futureSkewSec} ahead of this host's clock is invalid (a snapshot already in use is also distrusted if the clock
 *       later falls that far behind it). Startup without a usable snapshot fails. A token signed by a key that is not in the snapshot is rejected.
 *   <li>Caller identity = validated {@code iss} + {@code sub}. ID tokens are not accepted: they carry the client id as audience and no API scope.
 *   <li>The staging bearer token is not consulted and cannot be used in this mode.
 * </ul>
 */
final class JwtAuth implements Authenticator {
    static final int MAX_FILE_BYTES = 256 * 1024;
    private static final long EARLIEST_PLAUSIBLE_REFRESH_MS = 1_577_836_800_000L; // 2020-01-01

    /** One consistent key set + freshness, replaced as a whole. {@code digest} is the SHA-256 of the file bytes it was parsed from. */
    private record Snapshot(JWKSet keys, long refreshedAtMs, String digest) {}

    private final String issuer;
    private final String scope;
    private final Path file;
    private final long reloadMs;
    private final long maxAgeMs;
    private final long futureSkewMs;
    private final LongSupplier clock;
    private final ConfigurableJWTProcessor<SecurityContext> processor;
    private volatile Snapshot active;
    private volatile String rejectedDigest = "";
    private volatile boolean unreadableLogged;
    private volatile long lastCheck;

    JwtAuth(String issuer, String audience, String scope, Path jwksFile, long leewaySec, long reloadSec, long maxAgeSec, long futureSkewSec, LongSupplier clockMillis) throws IOException {
        if (blank(issuer) || blank(audience) || blank(scope) || jwksFile == null) {
            throw new IOException("jwt mode requires issuer, audience, scope and a key snapshot file");
        }
        if (maxAgeSec <= 0) {
            throw new IOException("jwt mode requires a finite key freshness limit (NBAI_JWKS_MAX_AGE_SECONDS > 0)");
        }
        if (reloadSec < 0 || futureSkewSec < 0) {
            throw new IOException("reload interval and clock skew allowance must not be negative");
        }
        this.issuer = issuer;
        this.scope = scope;
        this.file = jwksFile;
        this.reloadMs = reloadSec * 1000;
        this.maxAgeMs = maxAgeSec * 1000;
        this.futureSkewMs = futureSkewSec * 1000;
        this.clock = clockMillis;
        long now = clock.getAsLong();
        byte[] bytes = readBounded();
        try {
            this.active = parse(bytes, now);
        } catch (ParseException e) {
            throw new IOException("the key snapshot is not valid JSON Web Key Set data");
        }
        this.lastCheck = now;
        if (now - active.refreshedAtMs() > maxAgeMs) {
            AccessLog.event("jwks snapshot is already older than the freshness limit; requests get 503 auth_keys_stale until a fresh snapshot is published");
        }
        DefaultJWTProcessor<SecurityContext> p = new DefaultJWTProcessor<>();
        // typ header: absent, "JWT" or "at+jwt" (RFC 9068 access token); anything else (e.g. other security-event JWTs) is refused.
        p.setJWSTypeVerifier((type, ctx) -> {
            if (type != null && !JOSEObjectType.JWT.equals(type) && !"at+jwt".equalsIgnoreCase(type.getType())) {
                throw new BadJOSEException("JOSE header typ rejected");
            }
        });
        JWKSource<SecurityContext> source = (selector, ctx) -> selector.select(active.keys());
        p.setJWSKeySelector(new JWSVerificationKeySelector<>(Set.of(JWSAlgorithm.RS256, JWSAlgorithm.ES256), source));
        DefaultJWTClaimsVerifier<SecurityContext> verifier = new DefaultJWTClaimsVerifier<SecurityContext>(
                new HashSet<>(List.of(audience)), new JWTClaimsSet.Builder().issuer(issuer).build(), new HashSet<>(List.of("exp", "sub", "iss")), new HashSet<String>());
        verifier.setMaxClockSkew((int) leewaySec);
        p.setJWTClaimsSetVerifier(verifier);
        this.processor = p;
    }

    private static boolean blank(String s) {
        return s == null || s.isBlank();
    }

    /** Reads the snapshot file, never more than {@link #MAX_FILE_BYTES}. */
    private byte[] readBounded() throws IOException {
        try (InputStream in = Files.newInputStream(file)) {
            byte[] b = in.readNBytes(MAX_FILE_BYTES + 1);
            if (b.length > MAX_FILE_BYTES) {
                throw new IOException("the key snapshot file is too large");
            }
            return b;
        } catch (IOException e) {
            throw new IOException(e.getMessage() != null && e.getMessage().startsWith("the key snapshot") ? e.getMessage() : "the key snapshot file is missing or unreadable");
        }
    }

    /** Parses and fully validates a candidate; throws without side effects. */
    private Snapshot parse(byte[] bytes, long now) throws IOException, ParseException {
        String json;
        try {
            json = StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT).onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(bytes)).toString();
        } catch (CharacterCodingException e) {
            throw new IOException("the key snapshot is not valid UTF-8");
        }
        Map<String, Object> m = JSONObjectUtils.parse(json);
        Object r = m.get("refreshed_at");
        if (!(r instanceof Number n) || n instanceof Double || n instanceof Float || n.longValue() < 0) {
            throw new IOException("the key snapshot has no valid integer refreshed_at (Unix seconds)");
        }
        long refreshedMs;
        try {
            refreshedMs = Math.multiplyExact(n.longValue(), 1000L);
        } catch (ArithmeticException e) {
            throw new IOException("the key snapshot refreshed_at is out of range");
        }
        if (refreshedMs < EARLIEST_PLAUSIBLE_REFRESH_MS) {
            throw new IOException("the key snapshot refreshed_at is implausibly old");
        }
        if (refreshedMs > now + futureSkewMs) {
            throw new IOException("the key snapshot refreshed_at is in the future beyond the allowed clock skew");
        }
        JWKSet set = JWKSet.parse(m).toPublicJWKSet();
        boolean usable = set.getKeys().stream().anyMatch(k -> k.getKeyID() != null && (k.getKeyType().getValue().equals("RSA") || k.getKeyType().getValue().equals("EC")));
        if (!usable) {
            throw new IOException("the key snapshot holds no usable RSA/EC key with a kid");
        }
        return new Snapshot(set, refreshedMs, sha256(bytes));
    }

    private static String sha256(byte[] b) {
        try {
            StringBuilder sb = new StringBuilder();
            for (byte x : MessageDigest.getInstance("SHA-256").digest(b)) {
                sb.append(String.format("%02x", x));
            }
            return sb.toString();
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    /**
     * Lazy, rate-limited check (on requests, at most once per reload interval). A changed file is applied only if it is a complete valid snapshot; otherwise the
     * active snapshot stays and its freshness deadline is NOT extended. Then freshness is enforced.
     */
    private synchronized void refresh() throws ApiException {
        long now = clock.getAsLong();
        if (now - lastCheck >= reloadMs) {
            lastCheck = now;
            try {
                byte[] bytes = readBounded();
                unreadableLogged = false;
                String digest = sha256(bytes);
                if (!digest.equals(active.digest()) && !digest.equals(rejectedDigest)) {
                    try {
                        active = parse(bytes, now);
                        rejectedDigest = "";
                        AccessLog.event("jwks snapshot applied (" + active.keys().getKeys().size() + " keys)");
                    } catch (IOException | ParseException e) {
                        rejectedDigest = digest;
                        AccessLog.event("jwks replacement rejected (" + (e instanceof ParseException ? "not valid JSON" : e.getMessage()) + "); keeping the last good snapshot until its freshness deadline");
                    }
                }
            } catch (IOException e) {
                if (!unreadableLogged) {
                    unreadableLogged = true;
                    AccessLog.event("jwks file unreadable; keeping the last good snapshot until its freshness deadline");
                }
            }
        }
        long age = now - active.refreshedAtMs();
        if (age > maxAgeMs) {
            throw new ApiException(503, "auth_keys_stale", "Authentication keys are out of date; try again later.", null, 60, "keys_stale");
        }
        if (age < -futureSkewMs) { // the clock fell far behind the snapshot: freshness cannot be trusted
            throw new ApiException(503, "auth_keys_stale", "Authentication keys are out of date; try again later.", null, 60, "clock_skew");
        }
    }

    @Override
    public Caller authenticate(String header) throws ApiException {
        if (header == null) {
            throw Authenticator.missing();
        }
        String token = Authenticator.bearer(header);
        if (token == null) {
            throw Authenticator.invalid("scheme");
        }
        refresh();
        SignedJWT jwt;
        try {
            jwt = SignedJWT.parse(token);
        } catch (ParseException e) {
            throw Authenticator.invalid("malformed");
        }
        if (jwt.getHeader().getKeyID() == null) {
            throw Authenticator.invalid("no_kid");
        }
        JWTClaimsSet claims;
        try {
            claims = processor.process(jwt, null);
        } catch (BadJWTException e) {
            String m = String.valueOf(e.getMessage());
            throw Authenticator.invalid(m.contains("Expired") ? "expired" : m.contains("audience") ? "audience" : m.contains("iss") ? "issuer" : m.contains("not before") || m.contains("Before") ? "not_yet_valid" : "claims");
        } catch (BadJOSEException e) {
            String m = String.valueOf(e.getMessage());
            throw Authenticator.invalid(m.contains("No matching key") ? "unknown_kid" : m.contains("Invalid signature") ? "signature" : "jose");
        } catch (JOSEException e) {
            throw Authenticator.invalid("jose");
        }
        String sub = claims.getSubject();
        if (sub == null || sub.isBlank()) {
            throw Authenticator.invalid("no_sub");
        }
        if (!scopes(claims).contains(scope)) {
            throw new ApiException(403, "insufficient_scope", "The token does not grant the required scope.",
                    "Bearer realm=\"notebook-ai\", error=\"insufficient_scope\", scope=\"" + scope + "\"", null, "scope");
        }
        return new Caller(issuer + "|" + sub);
    }

    private static Set<String> scopes(JWTClaimsSet c) {
        Set<String> out = new HashSet<>();
        try {
            String s = c.getStringClaim("scope");
            if (s != null) {
                for (String x : s.trim().split("\\s+")) {
                    out.add(x);
                }
            }
        } catch (ParseException ignored) {
            // not a string: ignore
        }
        try {
            List<String> l = c.getStringListClaim("scp");
            if (l != null) {
                out.addAll(l);
            }
        } catch (ParseException ignored) {
            // not a list: ignore
        }
        try {
            String one = c.getStringClaim("scp");
            if (one != null) {
                for (String x : one.trim().split("\\s+")) {
                    out.add(x);
                }
            }
        } catch (ParseException ignored) {
            // a list: already handled
        }
        return out;
    }
}
