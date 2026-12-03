package notebookai.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.nimbusds.jose.JOSEObjectType;
import com.nimbusds.jose.JWSAlgorithm;
import com.nimbusds.jose.jwk.RSAKey;
import com.nimbusds.jose.jwk.gen.RSAKeyGenerator;
import com.nimbusds.jwt.JWTClaimsSet;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.FileTime;
import java.util.Date;
import java.util.concurrent.atomic.AtomicLong;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/**
 * Token validation against a LOCAL test issuer, and the key-snapshot contract: content-digest reload (not mtime), whole-snapshot replacement, freshness taken from the
 * snapshot's refreshed_at (re-reading, touching or restarting never renews it), invalid replacements never extend it, fail-closed startup. A fake clock drives freshness.
 */
class JwtAuthTest {
    static final long HOUR = 3_600_000L;
    @TempDir Path tmp;
    JwtTestSupport t;
    Path jwks;
    AtomicLong now;

    @BeforeEach
    void setUp() throws Exception {
        t = new JwtTestSupport();
        jwks = tmp.resolve("jwks.json");
        now = new AtomicLong(System.currentTimeMillis());
        publish(t.rsa, t.ec);
    }

    long nowSeconds() { return now.get() / 1000; }

    /** Atomic publication with refreshed_at = the fake clock's current time (a successful provider refresh). */
    void publish(com.nimbusds.jose.jwk.JWK... keys) throws Exception {
        JwtTestSupport.publishAtomically(jwks, JwtTestSupport.snapshotJson(nowSeconds(), keys));
    }

    JwtAuth auth() throws Exception { return auth(3600); }

    JwtAuth auth(long maxAgeSec) throws Exception {
        return new JwtAuth(JwtTestSupport.ISS, JwtTestSupport.AUD, JwtTestSupport.SCOPE, jwks, 30, 5, maxAgeSec, 300, now::get);
    }

    String token(String sub) throws Exception { return t.rsaToken(JwtTestSupport.claims(sub, 300).build()); }

    static void assertRejected(JwtAuth a, String token, int status, String code) {
        ApiException e = assertThrows(ApiException.class, () -> a.authenticate("Bearer " + token));
        assertEquals(status, e.status());
        assertEquals(code, e.code());
        if (status == 401) {
            assertTrue(e.challenge().startsWith("Bearer"));
        }
    }

    static void assertStale(JwtAuth a, String token) {
        assertRejected(a, token, 503, "auth_keys_stale");
    }

    // ------------------------------------------------------------------------------------------------------------- token validation

    @Test
    void validRsaAndEcTokensAreAcceptedAndCallerComesFromIssuerAndSubject() throws Exception {
        JwtAuth a = auth();
        assertEquals(JwtTestSupport.ISS + "|user-1", a.authenticate("Bearer " + token("user-1")).id());
        assertEquals(JwtTestSupport.ISS + "|user-2", a.authenticate("bearer " + t.ecToken(JwtTestSupport.claims("user-2", 300).build())).id()); // at+jwt, scheme case-insensitive
        assertEquals(JwtTestSupport.ISS + "|u3", a.authenticate("Bearer " + t.rsaToken(JwtTestSupport.claims("u3", 300).claim("scope", null).claim("scp", java.util.List.of("x", JwtTestSupport.SCOPE)).build())).id());
        assertEquals(JwtTestSupport.ISS + "|u4", a.authenticate("Bearer " + t.rsaToken(JwtTestSupport.claims("u4", 300).claim("scope", null).claim("scp", "a " + JwtTestSupport.SCOPE).build())).id());
    }

    @Test
    void missingAndMalformedCredentialsAre401() throws Exception {
        JwtAuth a = auth();
        ApiException none = assertThrows(ApiException.class, () -> a.authenticate(null));
        assertEquals(401, none.status());
        assertFalse(none.challenge().contains("invalid_token"));
        assertRejected(a, "not.a.jwt", 401, "unauthorized");
        assertRejected(a, "garbage", 401, "unauthorized");
        assertEquals(401, assertThrows(ApiException.class, () -> a.authenticate("Basic dXNlcjpwYXNz")).status());
    }

    @Test
    void wrongSignatureIssuerAudienceAreRejected() throws Exception {
        JwtAuth a = auth();
        RSAKey other = new RSAKeyGenerator(2048).keyID("rsa-1").generate();
        assertRejected(a, JwtTestSupport.sign(other, JWSAlgorithm.RS256, null, "rsa-1", JwtTestSupport.claims("u", 300).build()), 401, "unauthorized");
        assertRejected(a, t.rsaToken(JwtTestSupport.claims("u", 300).issuer("https://evil.test.invalid/").build()), 401, "unauthorized");
        assertRejected(a, t.rsaToken(JwtTestSupport.claims("u", 300).audience("some-other-api").build()), 401, "unauthorized");
        assertRejected(a, t.rsaToken(JwtTestSupport.claims("u", 300).audience("mobile-client-id").build()), 401, "unauthorized"); // ID-token-like
    }

    @Test
    void expiryAndNotBeforeAreEnforcedWithBoundedLeeway() throws Exception {
        JwtAuth a = auth();
        assertRejected(a, t.rsaToken(JwtTestSupport.claims("u", -120).build()), 401, "unauthorized");
        a.authenticate("Bearer " + t.rsaToken(JwtTestSupport.claims("u", -10).build()));
        assertRejected(a, t.rsaToken(JwtTestSupport.claims("u", 300).notBeforeTime(new Date(System.currentTimeMillis() + 120_000)).build()), 401, "unauthorized");
        assertRejected(a, t.rsaToken(new JWTClaimsSet.Builder().issuer(JwtTestSupport.ISS).audience(JwtTestSupport.AUD).subject("u").claim("scope", JwtTestSupport.SCOPE).build()), 401, "unauthorized");
        assertRejected(a, t.rsaToken(new JWTClaimsSet.Builder().issuer(JwtTestSupport.ISS).audience(JwtTestSupport.AUD).claim("scope", JwtTestSupport.SCOPE).expirationTime(new Date(System.currentTimeMillis() + 60_000)).build()), 401, "unauthorized");
    }

    @Test
    void missingScopeIs403WithAScopeChallenge() throws Exception {
        JwtAuth a = auth();
        ApiException e = assertThrows(ApiException.class, () -> a.authenticate("Bearer " + t.rsaToken(JwtTestSupport.claims("u", 300).claim("scope", "openid profile").build())));
        assertEquals(403, e.status());
        assertEquals("insufficient_scope", e.code());
        assertTrue(e.challenge().contains("insufficient_scope") && e.challenge().contains(JwtTestSupport.SCOPE));
    }

    @Test
    void unsafeAlgorithmsAndMissingKidAreRejected() throws Exception {
        JwtAuth a = auth();
        assertRejected(a, JwtTestSupport.unsigned(JwtTestSupport.claims("u", 300).build()), 401, "unauthorized");
        assertRejected(a, t.hmacConfusionToken(JwtTestSupport.claims("u", 300).build()), 401, "unauthorized");
        assertRejected(a, JwtTestSupport.sign(t.rsa, JWSAlgorithm.RS256, null, null, JwtTestSupport.claims("u", 300).build()), 401, "unauthorized");
        assertRejected(a, JwtTestSupport.sign(t.rsa, JWSAlgorithm.RS256, null, "unknown-kid", JwtTestSupport.claims("u", 300).build()), 401, "unauthorized");
        assertRejected(a, JwtTestSupport.sign(t.rsa, JWSAlgorithm.RS384, null, "rsa-1", JwtTestSupport.claims("u", 300).build()), 401, "unauthorized");
        assertRejected(a, JwtTestSupport.sign(t.rsa, JWSAlgorithm.RS256, new JOSEObjectType("secevent+jwt"), "rsa-1", JwtTestSupport.claims("u", 300).build()), 401, "unauthorized");
    }

    @Test
    void jwtModeNeverFallsBackToAStagingCredential() throws Exception {
        JwtAuth a = auth();
        String staging = "unit-test-token-0123456789-abcdefghij";                      // what a staging deployment would accept
        assertRejected(a, staging, 401, "unauthorized");
        assertRejected(a, "x", 401, "unauthorized");
        assertThrows(ApiException.class, () -> a.authenticate("Bearer " + staging));
        // even with a staging token FILE sitting next to the snapshot, nothing in jwt mode reads or accepts it
        Files.writeString(tmp.resolve("api_token"), staging + "\n");
        assertRejected(auth(), staging, 401, "unauthorized");
    }

    // ------------------------------------------------------------------------------------------------------------- reload: content, not mtime

    @Test
    void sameMtimeAndSameSizeReplacementRetiresAKeyAndKeepsTheOthers() throws Exception {
        RSAKey k2 = new RSAKeyGenerator(2048).keyID("rsa-2").generate();
        RSAKey k3 = new RSAKeyGenerator(2048).keyID("rsa-3").generate();
        publish(t.rsa, t.ec, k2);
        FileTime mtime = FileTime.fromMillis(1_700_000_000_000L);
        Files.setLastModifiedTime(jwks, mtime);
        long sizeBefore = Files.size(jwks);
        JwtAuth a = auth();
        String retired = JwtTestSupport.sign(k2, JWSAlgorithm.RS256, null, "rsa-2", JwtTestSupport.claims("u", 300).build());
        a.authenticate("Bearer " + retired);                                          // k2 is trusted
        // the publisher retires k2 (and adds k3), same refreshed_at digits, replaces the file atomically, and the replacement carries the SAME mtime
        JwtTestSupport.publishAtomically(jwks, JwtTestSupport.snapshotJson(nowSeconds(), t.rsa, t.ec, k3));
        Files.setLastModifiedTime(jwks, mtime);
        assertEquals(sizeBefore, Files.size(jwks), "test premise: identical size");
        assertEquals(mtime, Files.getLastModifiedTime(jwks), "test premise: identical mtime");
        now.addAndGet(6_000);                                                         // one reload interval (5 s)
        assertRejected(a, retired, 401, "unauthorized");                              // k2 is gone
        a.authenticate("Bearer " + token("keeper"));                                  // a retained key still works
        a.authenticate("Bearer " + JwtTestSupport.sign(k3, JWSAlgorithm.RS256, null, "rsa-3", JwtTestSupport.claims("u", 300).build()));
    }

    @Test
    void aValidReplacementTakesEffectAsAWholeAndNothingIsMergedBack() throws Exception {
        RSAKey k2 = new RSAKeyGenerator(2048).keyID("rsa-2").generate();
        publish(t.rsa, t.ec, k2);
        JwtAuth a = auth();
        String viaK2 = JwtTestSupport.sign(k2, JWSAlgorithm.RS256, null, "rsa-2", JwtTestSupport.claims("u", 300).build());
        a.authenticate("Bearer " + viaK2);
        publish(t.ec);                                                                // only the EC key remains
        now.addAndGet(6_000);
        assertRejected(a, viaK2, 401, "unauthorized");
        assertRejected(a, token("rsa-1-too"), 401, "unauthorized");                   // rsa-1 was not carried over either
        a.authenticate("Bearer " + t.ecToken(JwtTestSupport.claims("u", 300).build()));
    }

    // ------------------------------------------------------------------------------------------------------------- freshness

    @Test
    void successfulRefreshWithUnchangedKeysRenewsFreshnessButRereadingTouchingAndRestartingDoNot() throws Exception {
        JwtAuth a = auth();                                                           // snapshot refreshed_at = T0, limit 1 h
        String tok = token("u");
        now.addAndGet(50 * 60_000L);                                                  // T0 + 50 min
        a.authenticate("Bearer " + tok);                                              // still fresh; the file is re-read here (interval elapsed)
        Files.setLastModifiedTime(jwks, FileTime.fromMillis(now.get()));              // touching the file...
        Files.writeString(jwks, Files.readString(jwks));                              // ...and rewriting identical bytes...
        JwtAuth restarted = auth();                                                   // ...and a restart against the same snapshot
        now.addAndGet(11 * 60_000L);                                                  // T0 + 61 min
        assertStale(a, tok);                                                          // none of them renewed freshness
        assertStale(restarted, tok);                                                  // restart did not reset the age
        // a successful provider refresh with UNCHANGED keys (new refreshed_at) renews it
        publish(t.rsa, t.ec);                                                         // refreshed_at = T0 + 61 min
        now.addAndGet(6_000);
        a.authenticate("Bearer " + tok);
        now.addAndGet(50 * 60_000L);                                                  // 50 min after the renewal: fresh; without it, T0 + 111 min would be stale
        a.authenticate("Bearer " + tok);
        now.addAndGet(11 * 60_000L);
        assertStale(a, tok);                                                          // the renewed deadline also passes
    }

    @Test
    void invalidOrUnreadableReplacementsNeverRenewFreshnessAndExpiredKeysFailClosedUntilAFreshPublication() throws Exception {
        JwtAuth a = auth();
        String tok = token("u");
        now.addAndGet(30 * 60_000L);
        Files.writeString(jwks, "{ not json");                                        // malformed replacement
        now.addAndGet(6_000);
        a.authenticate("Bearer " + tok);                                              // last good snapshot still within its deadline
        now.addAndGet(20 * 60_000L);                                                  // T0 + 50 min
        Files.delete(jwks);                                                           // unreadable (missing) file
        now.addAndGet(6_000);
        a.authenticate("Bearer " + tok);
        now.addAndGet(11 * 60_000L);                                                  // T0 + 61 min: the deadline was NOT extended by the bad files
        assertStale(a, tok);
        Files.writeString(jwks, "{ not json again");
        now.addAndGet(6_000);
        assertStale(a, tok);
        publish(t.rsa, t.ec);                                                         // a fresh, valid publication restores service
        now.addAndGet(6_000);
        a.authenticate("Bearer " + tok);
    }

    @Test
    void replacementsThatLackOrMisstateFreshnessAreRejectedAndKeepTheOldSnapshot() throws Exception {
        JwtAuth a = auth();
        String tok = token("u");
        long ok = nowSeconds();
        com.nimbusds.jose.jwk.JWK[] keys = {t.rsa, t.ec};
        String good = JwtTestSupport.snapshotJson(ok, keys);
        String[] bad = {
            good.replace("\"refreshed_at\":" + ok, ""),                               // missing (a plain JWKS is not a snapshot)
            good.replace("\"refreshed_at\":" + ok, "\"refreshed_at\":\"" + ok + "\""),  // string
            good.replace("\"refreshed_at\":" + ok, "\"refreshed_at\":" + ok + ".5"),    // not an integer
            good.replace("\"refreshed_at\":" + ok, "\"refreshed_at\":-5"),              // negative
            good.replace("\"refreshed_at\":" + ok, "\"refreshed_at\":1000"),            // implausibly old
            good.replace("\"refreshed_at\":" + ok, "\"refreshed_at\":" + (ok + 3600)),  // an hour in the future, beyond the 300 s skew allowance
            good.replace("\"refreshed_at\":" + ok, "\"refreshed_at\":99999999999999999"), // out of range
            "{\"keys\":[],\"refreshed_at\":" + ok + "}",                              // no usable key
            "x".repeat(JwtAuth.MAX_FILE_BYTES + 10),                                  // over the size bound
        };
        for (String b : bad) {
            Files.writeString(jwks, b);
            now.addAndGet(6_000);
            a.authenticate("Bearer " + tok);                                          // the old snapshot is still the active one
        }
        Files.writeString(jwks, JwtTestSupport.snapshotJson(ok + 200, keys));           // 200 s ahead: inside the allowed skew, accepted
        now.addAndGet(6_000);
        a.authenticate("Bearer " + tok);
    }

    @Test
    void aFreshnessMoreThanTheSkewAheadOfTheClockIsDistrustedEvenForAnActiveSnapshot() throws Exception {
        JwtAuth a = auth();
        String tok = token("u");
        a.authenticate("Bearer " + tok);
        now.addAndGet(-2 * HOUR);                                                     // the host clock jumps two hours back
        ApiException e = assertThrows(ApiException.class, () -> a.authenticate("Bearer " + tok));
        assertEquals(503, e.status());
        assertEquals("auth_keys_stale", e.code());
        assertEquals(60, e.retryAfterSeconds());
    }

    // ------------------------------------------------------------------------------------------------------------- startup is fail closed

    @Test
    void startupFailsClosedWithoutCompleteConfigurationAFiniteFreshnessLimitOrAUsableSnapshot() throws Exception {
        assertThrows(IOException.class, () -> new JwtAuth("", JwtTestSupport.AUD, JwtTestSupport.SCOPE, jwks, 30, 5, 3600, 300, now::get));
        assertThrows(IOException.class, () -> new JwtAuth(JwtTestSupport.ISS, "", JwtTestSupport.SCOPE, jwks, 30, 5, 3600, 300, now::get));
        assertThrows(IOException.class, () -> new JwtAuth(JwtTestSupport.ISS, JwtTestSupport.AUD, "", jwks, 30, 5, 3600, 300, now::get));
        assertThrows(IOException.class, () -> auth(0));                                // unlimited freshness is refused
        assertThrows(IOException.class, () -> auth(-1));
        assertThrows(IOException.class, () -> new JwtAuth(JwtTestSupport.ISS, JwtTestSupport.AUD, JwtTestSupport.SCOPE, tmp.resolve("missing.json"), 30, 5, 3600, 300, now::get));
        Files.writeString(jwks, "{\"keys\":[]}");
        assertThrows(IOException.class, () -> auth());
        Files.writeString(jwks, JwtTestSupport.snapshotJson(nowSeconds(), t.rsa).replace("\"refreshed_at\"", "\"x\""));
        assertThrows(IOException.class, () -> auth());                                 // a plain JWKS without freshness is not a usable snapshot
        Files.writeString(jwks, "nonsense");
        IOException e = assertThrows(IOException.class, () -> auth());
        assertFalse(e.getMessage().contains(tmp.toString()), "no path in the message");
        JwtTestSupport.writeSnapshot(jwks, nowSeconds() + 7200, t.rsa);                // two hours ahead
        assertThrows(IOException.class, () -> auth());
    }

    @Test
    void anAlreadyExpiredSnapshotStartsButEveryRequestIs503UntilItIsReplaced() throws Exception {
        JwtTestSupport.writeSnapshot(jwks, nowSeconds() - 7200, t.rsa, t.ec);          // refreshed two hours ago, limit one hour
        JwtAuth a = auth();
        assertStale(a, token("u"));
        publish(t.rsa, t.ec);
        now.addAndGet(6_000);
        a.authenticate("Bearer " + token("u"));
        assertNotEquals(0, a.authenticate("Bearer " + token("u")).id().length());
    }
}
