package notebookai.api;

import com.nimbusds.jose.JOSEObjectType;
import com.nimbusds.jose.JWSAlgorithm;
import com.nimbusds.jose.JWSHeader;
import com.nimbusds.jose.crypto.ECDSASigner;
import com.nimbusds.jose.crypto.MACSigner;
import com.nimbusds.jose.crypto.RSASSASigner;
import com.nimbusds.jose.jwk.ECKey;
import com.nimbusds.jose.jwk.JWK;
import com.nimbusds.jose.jwk.JWKSet;
import com.nimbusds.jose.jwk.RSAKey;
import com.nimbusds.jose.jwk.gen.ECKeyGenerator;
import com.nimbusds.jose.jwk.gen.RSAKeyGenerator;
import com.nimbusds.jwt.JWTClaimsSet;
import com.nimbusds.jwt.PlainJWT;
import com.nimbusds.jwt.SignedJWT;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Date;
import java.util.List;
import java.util.UUID;

/** A LOCAL TEST ISSUER: generates throwaway keys, writes JWKS files and signs tokens. Nothing here talks to a real identity provider. */
final class JwtTestSupport {
    static final String ISS = "https://issuer.test.invalid/";
    static final String AUD = "notebook-ai-ocr-api";
    static final String SCOPE = "ocr:recognize";

    final RSAKey rsa;
    final ECKey ec;

    JwtTestSupport() throws Exception {
        rsa = new RSAKeyGenerator(2048).keyID("rsa-1").generate();
        ec = new ECKeyGenerator(com.nimbusds.jose.jwk.Curve.P_256).keyID("ec-1").generate();
    }

    /** A snapshot in the production file contract: a JWK Set plus {@code refreshed_at} (Unix seconds), written in place. */
    static void writeJwks(Path file, JWK... keys) throws Exception {
        writeSnapshot(file, System.currentTimeMillis() / 1000, keys);
    }

    static String snapshotJson(long refreshedAtSeconds, JWK... keys) throws Exception {
        java.util.Map<String, Object> m = new java.util.LinkedHashMap<>(new JWKSet(List.of(keys)).toPublicJWKSet().toJSONObject());
        m.put("refreshed_at", refreshedAtSeconds);
        return com.nimbusds.jose.util.JSONObjectUtils.toJSONString(m);
    }

    static void writeSnapshot(Path file, long refreshedAtSeconds, JWK... keys) throws Exception {
        Files.writeString(file, snapshotJson(refreshedAtSeconds, keys));
    }

    /** What the trusted publisher does: write a temp file in the same directory, then rename it over the snapshot (atomic). */
    static void publishAtomically(Path file, String json) throws Exception {
        Path tmp = file.resolveSibling(".jwks.tmp");
        Files.writeString(tmp, json);
        Files.move(tmp, file, java.nio.file.StandardCopyOption.ATOMIC_MOVE, java.nio.file.StandardCopyOption.REPLACE_EXISTING);
    }

    static JWTClaimsSet.Builder claims(String sub, long expSecondsFromNow) {
        long now = System.currentTimeMillis();
        return new JWTClaimsSet.Builder().issuer(ISS).audience(AUD).subject(sub).claim("scope", "openid " + SCOPE)
                .issueTime(new Date(now)).expirationTime(new Date(now + expSecondsFromNow * 1000)).jwtID(UUID.randomUUID().toString());
    }

    static String sign(RSAKey key, JWSAlgorithm alg, JOSEObjectType typ, String kid, JWTClaimsSet c) throws Exception {
        JWSHeader.Builder h = new JWSHeader.Builder(alg);
        if (kid != null) {
            h.keyID(kid);
        }
        if (typ != null) {
            h.type(typ);
        }
        SignedJWT jwt = new SignedJWT(h.build(), c);
        jwt.sign(new RSASSASigner(key));
        return jwt.serialize();
    }

    String rsaToken(JWTClaimsSet c) throws Exception {
        return sign(rsa, JWSAlgorithm.RS256, null, "rsa-1", c);
    }

    String ecToken(JWTClaimsSet c) throws Exception {
        SignedJWT jwt = new SignedJWT(new JWSHeader.Builder(JWSAlgorithm.ES256).keyID("ec-1").type(new JOSEObjectType("at+jwt")).build(), c);
        jwt.sign(new ECDSASigner(ec));
        return jwt.serialize();
    }

    /** HS256 signed with the PUBLIC key bytes as the secret: the classic algorithm-confusion attack. */
    String hmacConfusionToken(JWTClaimsSet c) throws Exception {
        byte[] secret = new byte[32];
        System.arraycopy(rsa.toPublicJWK().getModulus().decode(), 0, secret, 0, 32);
        SignedJWT jwt = new SignedJWT(new JWSHeader.Builder(JWSAlgorithm.HS256).keyID("rsa-1").build(), c);
        jwt.sign(new MACSigner(secret));
        return jwt.serialize();
    }

    static String unsigned(JWTClaimsSet c) {
        return new PlainJWT(c).serialize();
    }
}
