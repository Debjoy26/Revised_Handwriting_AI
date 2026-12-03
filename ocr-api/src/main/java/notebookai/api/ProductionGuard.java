package notebookai.api;

import java.util.Map;

/**
 * Fail-closed startup guard for production. The production Compose file sets {@code NBAI_PRODUCTION=1}; the private-staging file sets {@code NBAI_STAGING=1}.
 * Because each file only ADDS its own marker, combining the two files (in any order) leaves both markers set and is refused, instead of the later file silently
 * overriding the earlier one. In production the API refuses to start unless it is in jwt mode and no staging token file is present.
 */
final class ProductionGuard {
    private ProductionGuard() {}

    /** @return a sanitized reason the process must not start, or null when the configuration is acceptable */
    static String violation(Map<String, String> env, boolean stagingTokenFilePresent) {
        boolean production = flag(env.get("NBAI_PRODUCTION"));
        boolean staging = flag(env.get("NBAI_STAGING"));
        if (production && staging) {
            return "NBAI_PRODUCTION and NBAI_STAGING are both set: conflicting deployment files";
        }
        if (!production) {
            return null;
        }
        String mode = env.get("NBAI_AUTH_MODE");
        if (!"jwt".equals(mode)) {
            return "production requires NBAI_AUTH_MODE=jwt";
        }
        if (stagingTokenFilePresent) {
            return "production must not have a staging token file mounted";
        }
        return null;
    }

    private static boolean flag(String v) {
        return v != null && (v.equals("1") || v.equalsIgnoreCase("true"));
    }
}
