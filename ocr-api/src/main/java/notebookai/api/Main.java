package notebookai.api;

import java.nio.file.Files;
import java.nio.file.Paths;

/**
 * Process entry point. Reads the runtime configuration from the environment, fails closed without valid credentials configuration, starts the HTTP
 * server (liveness immediately, readiness after the verified models are loaded) and installs a graceful-shutdown hook.
 *
 * <p>Authentication mode ({@code NBAI_AUTH_MODE}): {@code staging-token} (default; one shared development bearer token read from a mounted file) or
 * {@code jwt} (OAuth2 JWT access tokens validated against a local JWKS file; the staging token is never read or accepted in this mode).
 */
public final class Main {
    private Main() {}

    public static void main(String[] args) throws Exception {
        ApiConfig cfg;
        Authenticator auth;
        Quota quota;
        try {
            cfg = ApiConfig.fromEnv();
            String mode = env("NBAI_AUTH_MODE", "staging-token");
            // Deployment guard (production is jwt-only; conflicting production/staging markers are refused). The staging token file may be at the configured path or the default one.
            boolean stagingFile = Files.exists(cfg.tokenFile()) || Files.exists(Paths.get("/run/secrets/nbai_api_token"));
            java.util.Map<String, String> envMap = new java.util.HashMap<>(System.getenv());
            envMap.put("NBAI_AUTH_MODE", mode);
            String violation = ProductionGuard.violation(envMap, stagingFile);
            if (violation != null) {
                throw new IllegalStateException(violation);
            }
            int defaultQuota;
            switch (mode) {
                case "staging-token" -> {
                    auth = TokenAuth.fromFile(cfg.tokenFile());
                    defaultQuota = 0;
                }
                case "jwt" -> {
                    auth = new JwtAuth(required("NBAI_JWT_ISSUER"), required("NBAI_JWT_AUDIENCE"), env("NBAI_JWT_SCOPE", "ocr:recognize"),
                            Paths.get(env("NBAI_JWT_JWKS_FILE", "/etc/nbai/jwks/jwks.json")), num("NBAI_JWT_LEEWAY_SECONDS", 30),
                            num("NBAI_JWKS_RELOAD_SECONDS", 30), num("NBAI_JWKS_MAX_AGE_SECONDS", 604_800), numOrZero("NBAI_JWKS_FUTURE_SKEW_SECONDS", 300), System::currentTimeMillis);
                    defaultQuota = 30;
                }
                default -> throw new IllegalArgumentException("NBAI_AUTH_MODE must be 'staging-token' or 'jwt'");
            }
            quota = new Quota((int) numOrZero("NBAI_QUOTA_REQUESTS", defaultQuota), num("NBAI_QUOTA_WINDOW_SECONDS", 60) * 1000, (int) num("NBAI_QUOTA_MAX_CALLERS", 10_000), System::currentTimeMillis);
            AccessLog.event("auth mode: " + mode + "; per-caller quota: " + (quota.enabled() ? quota.limit() + " requests per " + quota.windowMs() / 1000 + " s (in-memory, single instance, reset on restart)" : "disabled"));
        } catch (Exception e) {
            System.err.println("FATAL: refusing to start: " + e.getMessage());
            System.exit(2);
            return;
        }
        ApiServer server = new ApiServer(cfg, auth, quota, () -> EngineRecognizer.open(cfg.modelsDir()), ApiImageDecoder::decode);
        try {
            server.start();
        } catch (Exception e) {
            System.err.println("FATAL: could not start the HTTP server: " + e.getClass().getSimpleName());
            System.exit(1);
            return;
        }
        AccessLog.event("listening on port " + server.port() + " (rev " + env("NBAI_SOURCE_REV", "unknown") + ", dirty " + env("NBAI_SOURCE_DIRTY", "unknown") + "); readiness follows model verification");
        Runtime.getRuntime().addShutdownHook(new Thread(server::shutdown, "nbai-shutdown"));
    }

    private static String env(String n, String fallback) {
        String v = System.getenv(n);
        return v == null || v.isEmpty() ? fallback : v;
    }

    private static String required(String n) {
        String v = System.getenv(n);
        if (v == null || v.isBlank()) {
            throw new IllegalArgumentException(n + " is required in jwt mode");
        }
        return v;
    }

    private static long num(String n, long fallback) {
        return numOrZero(n, fallback) > 0 ? numOrZero(n, fallback) : (fallback == 0 ? 0 : fail(n));
    }

    /** Non-negative integer from the environment (0 allowed), or the fallback when unset. */
    private static long numOrZero(String n, long fallback) {
        String v = System.getenv(n);
        if (v == null || v.isEmpty()) {
            return fallback;
        }
        try {
            long x = Long.parseLong(v.trim());
            if (x < 0) {
                fail(n);
            }
            return x;
        } catch (NumberFormatException e) {
            return fail(n);
        }
    }

    private static long fail(String n) {
        throw new IllegalArgumentException(n + " must be a non-negative integer");
    }
}
