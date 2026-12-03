package notebookai.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.Map;
import org.junit.jupiter.api.Test;

/** The deployment guard: production is jwt-only and refuses conflicting or staging-flavoured configuration; non-production setups are unaffected. */
class ProductionGuardTest {
    @Test
    void theSupportedProductionConfigurationIsAccepted() {
        assertNull(ProductionGuard.violation(Map.of("NBAI_PRODUCTION", "1", "NBAI_AUTH_MODE", "jwt"), false));
        assertNull(ProductionGuard.violation(Map.of("NBAI_PRODUCTION", "TRUE", "NBAI_AUTH_MODE", "jwt"), false));
    }

    @Test
    void productionRefusesNonJwtModesAStagingSecretAndConflictingMarkers() {
        assertNotNull(ProductionGuard.violation(Map.of("NBAI_PRODUCTION", "1", "NBAI_AUTH_MODE", "staging-token"), false));   // staging-mode override
        assertNotNull(ProductionGuard.violation(Map.of("NBAI_PRODUCTION", "1"), false));                                       // mode unset -> image default staging-token
        assertNotNull(ProductionGuard.violation(Map.of("NBAI_PRODUCTION", "1", "NBAI_AUTH_MODE", "jwt"), true));               // both auth overlays: secret mounted
        assertNotNull(ProductionGuard.violation(Map.of("NBAI_PRODUCTION", "1", "NBAI_STAGING", "1", "NBAI_AUTH_MODE", "jwt"), false)); // production + staging files
        assertNotNull(ProductionGuard.violation(Map.of("NBAI_PRODUCTION", "1", "NBAI_STAGING", "true", "NBAI_AUTH_MODE", "staging-token"), true));
        String why = ProductionGuard.violation(Map.of("NBAI_PRODUCTION", "1", "NBAI_AUTH_MODE", "staging-token"), false);
        assertTrue(why.contains("jwt") && !why.contains("/"), "sanitized reason: " + why);
    }

    @Test
    void nonProductionConfigurationsAreNotAffected() {
        assertNull(ProductionGuard.violation(Map.of("NBAI_AUTH_MODE", "staging-token"), true));    // local / private staging
        assertNull(ProductionGuard.violation(Map.of("NBAI_STAGING", "1", "NBAI_AUTH_MODE", "staging-token"), true));
        assertNull(ProductionGuard.violation(Map.of("NBAI_AUTH_MODE", "jwt"), true));               // local jwt, even with a stray secret
        assertEquals(null, ProductionGuard.violation(Map.of(), false));
    }
}
