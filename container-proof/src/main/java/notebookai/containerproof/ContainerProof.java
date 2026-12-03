package notebookai.containerproof;

import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.net.NetworkInterface;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import javax.imageio.ImageIO;
import notebookai.ocr.DesktopImageIO;
import notebookai.ocr.ModelAssets;
import notebookai.ocr.OcrEngine;
import notebookai.ocr.OcrException;
import notebookai.ocr.OcrResult;
import notebookai.ocr.PixelImage;

/**
 * Headless container proof for the OCR engine. It contains NO recognition logic: it verifies the mounted models, opens the engine through its
 * documented lifecycle, decodes through the unmodified desktop image adapter and calls {@link OcrEngine}.
 *
 * <p>Privacy: it never prints OCR text, image bytes or file contents; comparisons are reported as PASS/FAIL, single images as dimensions, region
 * counts and a SHA-256 of the text. It opens no sockets and makes no outbound request.
 *
 * <p>Exit codes: 0 all required checks passed; 1 a required check failed; 2 usage or model problem (missing mount, checksum mismatch);
 * 3 the image given with {@code --image} is missing, unreadable, unsupported or corrupt.
 */
public final class ContainerProof {

    private static final int EXIT_OK = 0;
    private static final int EXIT_FAIL = 1;
    private static final int EXIT_MODELS = 2;
    private static final int EXIT_IMAGE = 3;

    /** Identity of the committed public fixture (docs/ENGINE.md section 4); a different file would make the comparison meaningless. */
    private static final String PRINT_FIXTURE_SHA256 = "a38865f710864022deb17a09e22a6bd0dbf59b3f738979f9b2f7fc993d67dbe0";
    private static final String PRINT_FIXTURE = "print-900x500.png";
    private static final String PRINT_EXPECTED = "print-900x500.expected.txt";
    /** EXIF-rotated public photo, decodes to 1800x4000 (docs/MOBILE_HANDOFF.md section 3). Optional. */
    private static final String DEFAULT_PHOTO = "/photos/handwriting-test.jpg";

    private static final List<String[]> results = new ArrayList<>();
    private static boolean requiredFailed = false;

    private ContainerProof() {}

    public static void main(String[] args) {
        String modelsDir = env("NBAI_MODELS", "/models");
        String fixturesDir = env("NBAI_FIXTURES", "/fixtures");
        String imageArg = null;
        String photo = env("NBAI_PHOTO", DEFAULT_PHOTO);
        int iterations = 5;
        for (int i = 0; i < args.length; i++) {
            switch (args[i]) {
                case "--models" -> modelsDir = need(args, ++i);
                case "--fixtures" -> fixturesDir = need(args, ++i);
                case "--photo" -> photo = need(args, ++i);
                case "--image" -> imageArg = need(args, ++i);
                case "--iterations" -> iterations = Integer.parseInt(need(args, ++i));
                default -> usage("unknown argument: " + args[i]);
            }
        }
        System.exit(run(Paths.get(modelsDir), Paths.get(fixturesDir), Paths.get(photo), imageArg, iterations));
    }

    private static int run(Path models, Path fixtures, Path photo, String imageArg, int iterations) {
        describeRuntime();
        // Models first: a missing mount or checksum mismatch must fail clearly and early, before any native resource exists.
        ModelAssets assets = ModelAssets.fromDirectory(models.toFile());
        if (!Files.isDirectory(models)) {
            System.err.println("ERROR models: directory not found: " + models + " (mount the verified models read-only, e.g. -v \"$PWD/models:/models:ro\")");
            return EXIT_MODELS;
        }
        try {
            assets.verify();
        } catch (OcrException e) {
            System.err.println("ERROR models: verification failed: " + e.getMessage());
            return EXIT_MODELS;
        }
        check("model checksum verification (ModelAssets.verify)", true, "identity: " + ModelAssets.MODEL_IDENTITY, true);
        check("model mount is read-only", notWritable(models), models.toString(), true);

        if (imageArg != null) {
            return singleImage(assets, Paths.get(imageArg));
        }
        return fullProof(assets, fixtures, photo, iterations);
    }

    // ------------------------------------------------------------------------------------------------------------------------------ single image

    private static int singleImage(ModelAssets assets, Path image) {
        PixelImage px;
        try {
            px = DesktopImageIO.decode(image);
        } catch (OcrException | IOException | RuntimeException e) {
            System.err.println("ERROR image: cannot decode " + image + ": " + e.getClass().getSimpleName() + ": " + e.getMessage());
            return EXIT_IMAGE;
        }
        try (OcrEngine engine = OcrEngine.open(assets)) {
            long t = System.nanoTime();
            OcrResult r = engine.recognize(px);
            long ms = (System.nanoTime() - t) / 1_000_000;
            System.out.println("image: " + px.width() + "x" + px.height() + " regions=" + r.regions().size() + " text-sha256=" + sha256(r.combinedText().getBytes(StandardCharsets.UTF_8)) + " recognize-ms=" + ms);
            return EXIT_OK;
        } catch (OcrException | LinkageError e) {
            System.err.println("ERROR engine: " + e.getClass().getSimpleName() + ": " + e.getMessage());
            return EXIT_FAIL;
        }
    }

    // ------------------------------------------------------------------------------------------------------------------------------ full proof

    private static int fullProof(ModelAssets assets, Path fixtures, Path photo, int iterations) {
        Path png = fixtures.resolve(PRINT_FIXTURE);
        Path expectedFile = fixtures.resolve(PRINT_EXPECTED);
        if (!Files.isRegularFile(png) || !Files.isRegularFile(expectedFile)) {
            System.err.println("ERROR fixtures: " + PRINT_FIXTURE + " and " + PRINT_EXPECTED + " must exist in " + fixtures + " (mount src/test/resources/fixtures read-only)");
            return EXIT_MODELS;
        }
        check("fixture mount is read-only", notWritable(fixtures), fixtures.toString(), true);
        try {
            check("print fixture identity (SHA-256)", sha256(Files.readAllBytes(png)).equals(PRINT_FIXTURE_SHA256), "documented in docs/ENGINE.md", true);
            // Comparison rule (same as the committed Android proof): exact string equality with the expected file after removing its trailing newline.
            String expected = new String(Files.readAllBytes(expectedFile), StandardCharsets.UTF_8);
            if (expected.endsWith("\n")) {
                expected = expected.substring(0, expected.length() - 1);
            }

            PixelImage image = DesktopImageIO.decode(png);
            check("print fixture decodes to 900x500", image.width() == 900 && image.height() == 500, image.width() + "x" + image.height(), true);

            long t0 = System.nanoTime();
            OcrEngine engine = OcrEngine.open(assets);
            long openMs = (System.nanoTime() - t0) / 1_000_000;
            check("engine opens (native ONNX Runtime sessions created)", true, openMs + " ms", true);
            logMemory("after engine open");

            try {
                long t1 = System.nanoTime();
                OcrResult first = engine.recognize(image);
                long firstMs = (System.nanoTime() - t1) / 1_000_000;
                String firstText = first.combinedText();
                check("print fixture text equals the committed expected text", expected.equals(firstText),
                        "exact match; regions=" + first.regions().size() + "; first call " + firstMs + " ms", true);

                // Repeated inference in ONE engine session.
                boolean stable = true;
                List<Long> times = new ArrayList<>();
                for (int i = 0; i < iterations; i++) {
                    long t = System.nanoTime();
                    OcrResult again = engine.recognize(image);
                    times.add((System.nanoTime() - t) / 1_000_000);
                    stable &= again.combinedText().equals(firstText) && again.regions().size() == first.regions().size();
                }
                long min = Collections.min(times);
                long max = Collections.max(times);
                long mean = times.stream().mapToLong(Long::longValue).sum() / Math.max(1, times.size());
                check("repeated inference in one session is stable", stable,
                        iterations + " iterations; ms min/mean/max = " + min + "/" + mean + "/" + max + "; per-call " + times, true);
                logMemory("after " + iterations + " repeats");

                // Optional real photo with embedded EXIF (public sample): decode + one recognition timing; no transcript comparison here.
                if (Files.isRegularFile(photo)) {
                    PixelImage p = DesktopImageIO.decode(photo);
                    check("EXIF-rotated public photo decodes to 1800x4000 (orientation applied)", p.width() == 1800 && p.height() == 4000, p.width() + "x" + p.height(), true);
                    long t = System.nanoTime();
                    OcrResult pr = engine.recognize(p);
                    info("public photo recognition (not compared to any text): regions=" + pr.regions().size() + " time=" + (System.nanoTime() - t) / 1_000_000 + " ms");
                    logMemory("after 1800x4000 photo");
                } else {
                    notRun("EXIF-rotated public photo", photo + " not mounted (optional: -v \"$PWD/samples:/photos:ro\")");
                }
            } finally {
                engine.close();
            }

            // Documented contract: close() is idempotent; later calls throw OcrException; the models can be re-opened.
            engine.close();
            boolean closedFails = false;
            try {
                engine.recognize(PixelImage.wrapBgr(new byte[3 * 40 * 40], 40, 40));
            } catch (OcrException expectedFailure) {
                closedFails = true;
            }
            check("calls after close() fail with OcrException (close is idempotent)", closedFails, "", true);
            try (OcrEngine second = OcrEngine.open(assets)) {
                check("engine re-opens and reproduces the expected text after close", expected.equals(second.recognize(image).combinedText()), "", true);
            }

            orientationChecks();
            notRun("real phone photos, EXIF tags 1-8 from a camera", "pending: only generated JPEGs and one public EXIF-rotated sample were used");
            notRun("12 MP photo memory/latency", "pending: no such public fixture in the repository");
        } catch (OcrException | IOException | RuntimeException | LinkageError e) {
            // LinkageError: the native ONNX Runtime could not be loaded (for example a noexec /tmp). Never include OCR text; exception messages from the engine name files and causes only.
            check("proof run completed without an unexpected error", false, e.getClass().getSimpleName() + ": " + e.getMessage(), true);
        }
        return summary();
    }

    /**
     * Generated, non-private JPEGs with an Orientation tag of 1..8, decoded by the desktop adapter and compared with the pure-permutation reference
     * {@code PixelImage.withExifOrientation}. This mirrors {@code DesktopImageIOTest} (it is the same kind of check run in the container); it is
     * NOT the Android EXIF suite.
     */
    private static void orientationChecks() throws IOException, OcrException {
        BufferedImage img = new BufferedImage(37, 23, BufferedImage.TYPE_INT_RGB);
        for (int y = 0; y < 23; y++) {
            for (int x = 0; x < 37; x++) {
                img.setRGB(x, y, ((x * 255 / 36) << 16) | ((y * 255 / 22) << 8) | ((x * 7 + y * 13) & 0xFF));
            }
        }
        PixelImage normal = DesktopImageIO.decode(jpegWithOrientation(img, 1));
        boolean all = true;
        StringBuilder bad = new StringBuilder();
        for (int tag = 2; tag <= 8; tag++) {
            PixelImage got = DesktopImageIO.decode(jpegWithOrientation(img, tag));
            PixelImage want = normal.withExifOrientation(tag);
            boolean ok = got.width() == want.width() && got.height() == want.height() && java.util.Arrays.equals(got.bgr(), want.bgr())
                    && (tag < 5 || got.width() == 23);
            if (!ok) {
                all = false;
                bad.append(' ').append(tag);
            }
        }
        check("generated JPEG EXIF orientation tags 2-8 equal the permuted tag-1 decode", all, all ? "tags 2..8" : "mismatching tags:" + bad, true);
    }

    private static byte[] jpegWithOrientation(BufferedImage img, int orientation) throws IOException {
        ByteArrayOutputStream o = new ByteArrayOutputStream();
        ImageIO.write(img, "jpg", o);
        byte[] jpeg = o.toByteArray();
        byte[] tiff = {
            'M', 'M', 0, 42, 0, 0, 0, 8, // big-endian TIFF header, IFD0 at offset 8
            0, 1, // one entry
            0x01, 0x12, 0, 3, 0, 0, 0, 1, 0, (byte) orientation, 0, 0, // Orientation, SHORT, count 1
            0, 0, 0, 0 // no next IFD
        };
        byte[] exif = new byte[6 + tiff.length];
        System.arraycopy(new byte[] {'E', 'x', 'i', 'f', 0, 0}, 0, exif, 0, 6);
        System.arraycopy(tiff, 0, exif, 6, tiff.length);
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.write(jpeg, 0, 2);
        out.write(0xFF);
        out.write(0xE1);
        out.write((exif.length + 2) >> 8);
        out.write((exif.length + 2) & 0xFF);
        out.write(exif);
        out.write(jpeg, 2, jpeg.length - 2);
        return out.toByteArray();
    }

    // ------------------------------------------------------------------------------------------------------------------------------ environment

    private static void describeRuntime() {
        String rev = env("NBAI_SOURCE_REV", "unknown");
        String dirty = env("NBAI_SOURCE_DIRTY", "unknown");
        info("source revision (build arg, not verified by the process): " + rev + " dirty=" + dirty);
        info("java " + System.getProperty("java.version") + " " + System.getProperty("java.vm.name") + "; os " + System.getProperty("os.name") + " " + System.getProperty("os.arch")
                + "; cpus=" + Runtime.getRuntime().availableProcessors() + "; max-heap-mb=" + Runtime.getRuntime().maxMemory() / (1024 * 1024));
        long uid = uid();
        check("process runs as non-root", uid > 0, "uid=" + uid, true);
        info("cgroup memory limit: " + firstLine("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"));
        try {
            List<String> nics = new ArrayList<>();
            for (NetworkInterface n : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                if (n.isUp() && !n.isLoopback()) {
                    nics.add(n.getName());
                }
            }
            info("non-loopback network interfaces up: " + (nics.isEmpty() ? "none (run with --network none)" : nics));
        } catch (IOException e) {
            info("network interfaces: not readable");
        }
    }

    private static long uid() {
        try {
            for (String line : Files.readAllLines(Paths.get("/proc/self/status"))) {
                if (line.startsWith("Uid:")) {
                    return Long.parseLong(line.split("\\s+")[1]);
                }
            }
        } catch (IOException | RuntimeException ignored) {
            // fall through
        }
        return -1;
    }

    /** Process memory from /proc (VmRSS = now, VmHWM = peak since start) and the container cgroup counters, when readable. Single samples, not a profile. */
    private static void logMemory(String when) {
        String rss = "?";
        String hwm = "?";
        try {
            for (String line : Files.readAllLines(Paths.get("/proc/self/status"))) {
                if (line.startsWith("VmRSS:")) {
                    rss = line.substring(6).trim();
                } else if (line.startsWith("VmHWM:")) {
                    hwm = line.substring(6).trim();
                }
            }
        } catch (IOException ignored) {
            // leave "?"
        }
        info("memory " + when + ": process VmRSS=" + rss + " VmHWM=" + hwm + "; cgroup current=" + firstLine("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory/memory.usage_in_bytes")
                + " peak=" + firstLine("/sys/fs/cgroup/memory.peak", "/sys/fs/cgroup/memory/memory.max_usage_in_bytes"));
    }

    private static String firstLine(String... paths) {
        for (String p : paths) {
            try {
                return Files.readAllLines(Paths.get(p)).get(0).trim();
            } catch (IOException | RuntimeException ignored) {
                // try next
            }
        }
        return "n/a";
    }

    /** True when a file cannot be created in the directory (read-only mount, or no permission). A stray probe file is removed if creation unexpectedly worked. */
    private static boolean notWritable(Path dir) {
        try {
            Path probe = Files.createTempFile(dir, ".nbai-ro-probe", ".tmp");
            Files.deleteIfExists(probe);
            return false;
        } catch (IOException | RuntimeException expected) {
            return true;
        }
    }

    // ------------------------------------------------------------------------------------------------------------------------------ reporting

    private static void check(String name, boolean pass, String detail, boolean required) {
        results.add(new String[] {pass ? "PASS" : "FAIL", name});
        if (!pass && required) {
            requiredFailed = true;
        }
        System.out.println((pass ? "PASS " : "FAIL ") + name + (detail.isEmpty() ? "" : " :: " + detail));
    }

    private static void notRun(String name, String why) {
        results.add(new String[] {"NOT RUN", name});
        System.out.println("NOT RUN " + name + " :: " + why);
    }

    private static void info(String line) {
        System.out.println("INFO " + line);
    }

    private static int summary() {
        long pass = results.stream().filter(r -> r[0].equals("PASS")).count();
        long fail = results.stream().filter(r -> r[0].equals("FAIL")).count();
        long skipped = results.stream().filter(r -> r[0].equals("NOT RUN")).count();
        System.out.println("RESULT " + (requiredFailed ? "FAIL" : "PASS") + " (pass=" + pass + " fail=" + fail + " not-run=" + skipped + ")");
        return requiredFailed ? EXIT_FAIL : EXIT_OK;
    }

    private static String sha256(byte[] data) {
        try {
            byte[] h = MessageDigest.getInstance("SHA-256").digest(data);
            StringBuilder sb = new StringBuilder();
            for (byte b : h) {
                sb.append(String.format("%02x", b));
            }
            return sb.toString();
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static String env(String name, String fallback) {
        String v = System.getenv(name);
        return v == null || v.isEmpty() ? fallback : v;
    }

    private static String need(String[] args, int i) {
        if (i >= args.length) {
            usage("missing value for " + args[i - 1]);
        }
        return args[i];
    }

    private static void usage(String problem) {
        System.err.println("error: " + problem);
        System.err.println("usage: ContainerProof [--models DIR (default $NBAI_MODELS or /models)] [--fixtures DIR (default $NBAI_FIXTURES or /fixtures)]"
                + " [--photo FILE (default $NBAI_PHOTO or /photos/handwriting-test.jpg)] [--iterations N] [--image FILE (single-image check; prints no text)]");
        System.exit(EXIT_MODELS);
    }
}
