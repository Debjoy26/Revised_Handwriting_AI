package notebookai.api;

import java.nio.file.Path;
import java.nio.file.Paths;

/** Runtime configuration. Conservative development defaults; every limit can be overridden by environment variable (see README). */
public record ApiConfig(
        Path modelsDir,
        Path tokenFile,
        String bind,
        int port,
        long maxFileBytes,
        long maxBodyBytes,
        long maxPixels,
        int maxSide,
        long readDeadlineMs,
        long idleTimeoutMs,
        long inferenceDeadlineMs,
        long shutdownGraceMs,
        Path scratchDir) {

    public static ApiConfig defaults() {
        return new ApiConfig(Paths.get("/models"), Paths.get("/run/secrets/nbai_api_token"), "0.0.0.0", 8080,
                5L * 1024 * 1024, 6L * 1024 * 1024, 2_000_000L, 4096, 20_000, 10_000, 30_000, 60_000, Paths.get("/tmp/nbai-scratch"));
    }

    public static ApiConfig fromEnv() {
        ApiConfig d = defaults();
        return new ApiConfig(
                Paths.get(env("NBAI_MODELS", d.modelsDir.toString())),
                Paths.get(env("NBAI_API_TOKEN_FILE", d.tokenFile.toString())),
                env("NBAI_BIND", d.bind),
                (int) num("NBAI_PORT", d.port),
                num("NBAI_MAX_FILE_BYTES", d.maxFileBytes),
                num("NBAI_MAX_BODY_BYTES", d.maxBodyBytes),
                num("NBAI_MAX_PIXELS", d.maxPixels),
                (int) num("NBAI_MAX_SIDE", d.maxSide),
                num("NBAI_READ_DEADLINE_MS", d.readDeadlineMs),
                num("NBAI_IDLE_TIMEOUT_MS", d.idleTimeoutMs),
                num("NBAI_INFERENCE_DEADLINE_MS", d.inferenceDeadlineMs),
                num("NBAI_SHUTDOWN_GRACE_MS", d.shutdownGraceMs),
                Paths.get(env("NBAI_SCRATCH_DIR", d.scratchDir.toString())));
    }

    public ApiConfig withModels(Path p) { return new ApiConfig(p, tokenFile, bind, port, maxFileBytes, maxBodyBytes, maxPixels, maxSide, readDeadlineMs, idleTimeoutMs, inferenceDeadlineMs, shutdownGraceMs, scratchDir); }
    public ApiConfig withBind(String b, int p) { return new ApiConfig(modelsDir, tokenFile, b, p, maxFileBytes, maxBodyBytes, maxPixels, maxSide, readDeadlineMs, idleTimeoutMs, inferenceDeadlineMs, shutdownGraceMs, scratchDir); }
    public ApiConfig withBytes(long file, long body) { return new ApiConfig(modelsDir, tokenFile, bind, port, file, body, maxPixels, maxSide, readDeadlineMs, idleTimeoutMs, inferenceDeadlineMs, shutdownGraceMs, scratchDir); }
    public ApiConfig withPixels(long pixels, int side) { return new ApiConfig(modelsDir, tokenFile, bind, port, maxFileBytes, maxBodyBytes, pixels, side, readDeadlineMs, idleTimeoutMs, inferenceDeadlineMs, shutdownGraceMs, scratchDir); }
    public ApiConfig withDeadlines(long read, long idle, long inference, long grace) { return new ApiConfig(modelsDir, tokenFile, bind, port, maxFileBytes, maxBodyBytes, maxPixels, maxSide, read, idle, inference, grace, scratchDir); }
    public ApiConfig withScratch(Path p) { return new ApiConfig(modelsDir, tokenFile, bind, port, maxFileBytes, maxBodyBytes, maxPixels, maxSide, readDeadlineMs, idleTimeoutMs, inferenceDeadlineMs, shutdownGraceMs, p); }

    private static String env(String name, String fallback) {
        String v = System.getenv(name);
        return v == null || v.isEmpty() ? fallback : v;
    }

    private static long num(String name, long fallback) {
        String v = System.getenv(name);
        if (v == null || v.isEmpty()) {
            return fallback;
        }
        try {
            long n = Long.parseLong(v.trim());
            if (n <= 0) {
                throw new IllegalArgumentException(name + " must be a positive integer");
            }
            return n;
        } catch (NumberFormatException e) {
            throw new IllegalArgumentException(name + " must be a positive integer");
        }
    }
}
