package notebookai.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.PrintStream;
import java.net.InetAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Supplier;
import javax.imageio.ImageIO;
import notebookai.ocr.OcrException;
import notebookai.ocr.PixelImage;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/**
 * HTTP-level tests against a real Jetty server on loopback with a FAKE engine (deterministic empty output, failure, delay, overlap) and the real
 * image adapter. Requests are written as raw bytes so framing (Content-Length, chunking, stalls, disconnects) is fully controlled.
 */
class ApiServerTest {
    static final String TOKEN = "unit-test-token-0123456789-abcdefghij";
    static final ObjectMapper JSON = new ObjectMapper();

    @TempDir Path tmp;
    ApiConfig cfg;
    FakeRecognizer fake;
    AtomicInteger decodes;
    ApiServer server;

    /** A recognizer whose behavior the test controls. */
    static final class FakeRecognizer implements Recognizer {
        final AtomicInteger calls = new AtomicInteger();
        final AtomicInteger concurrent = new AtomicInteger();
        final AtomicInteger maxConcurrent = new AtomicInteger();
        final AtomicBoolean closed = new AtomicBoolean();
        final AtomicBoolean interrupted = new AtomicBoolean();
        volatile Supplier<String> text = () -> "fake text";
        volatile boolean fail;
        volatile CountDownLatch entered = new CountDownLatch(1);
        volatile CountDownLatch hold; // when set, recognize() blocks until counted down
        volatile long sleepMs;

        @Override
        public String recognize(PixelImage image) throws OcrException {
            calls.incrementAndGet();
            int now = concurrent.incrementAndGet();
            maxConcurrent.accumulateAndGet(now, Math::max);
            entered.countDown();
            try {
                if (hold != null) {
                    hold.await();
                }
                if (sleepMs > 0) {
                    Thread.sleep(sleepMs);
                }
            } catch (InterruptedException e) {
                interrupted.set(true);
            } finally {
                concurrent.decrementAndGet();
            }
            if (fail) {
                throw new OcrException("native failure with /private/path and secret details");
            }
            return text.get();
        }

        @Override
        public void close() {
            closed.set(true);
        }
    }

    @BeforeEach
    void setUp() {
        cfg = ApiConfig.defaults().withBind("127.0.0.1", 0).withScratch(tmp.resolve("scratch")).withDeadlines(5_000, 5_000, 10_000, 5_000);
        fake = new FakeRecognizer();
        decodes = new AtomicInteger();
    }

    @AfterEach
    void tearDown() {
        if (fake.hold != null) {
            fake.hold.countDown();
        }
        if (server != null) {
            server.shutdown();
        }
    }

    ApiServer start(EngineHost.Factory factory) throws Exception {
        Path tokenFile = tmp.resolve("token");
        Files.writeString(tokenFile, TOKEN + "\n");
        server = new ApiServer(cfg, TokenAuth.fromFile(tokenFile), factory, bytes -> {
            decodes.incrementAndGet();
            return ApiImageDecoder.decode(bytes);
        });
        server.start();
        return server;
    }

    ApiServer startReady() throws Exception {
        start(() -> fake);
        awaitReady();
        return server;
    }

    void awaitReady() throws Exception {
        for (int i = 0; i < 200 && !server.host().ready(); i++) {
            Thread.sleep(25);
        }
        assertTrue(server.host().ready(), "engine host became ready");
    }

    // ------------------------------------------------------------------------------------------------------------- helpers

    record Resp(int status, String headers, byte[] body) {
        String header(String name) {
            for (String line : headers.split("\r\n")) {
                if (line.toLowerCase().startsWith(name.toLowerCase() + ":")) {
                    return line.substring(name.length() + 1).trim();
                }
            }
            return null;
        }

        JsonNode json() throws IOException {
            return JSON.readTree(body);
        }

        String code() throws IOException {
            return json().path("error").path("code").asText(null);
        }
    }

    static byte[] png(int w, int h) throws IOException {
        BufferedImage img = new BufferedImage(w, h, BufferedImage.TYPE_BYTE_GRAY);
        ByteArrayOutputStream o = new ByteArrayOutputStream();
        ImageIO.write(img, "png", o);
        return o.toByteArray();
    }

    static byte[] jpeg(int w, int h) throws IOException {
        BufferedImage img = new BufferedImage(w, h, BufferedImage.TYPE_INT_RGB);
        ByteArrayOutputStream o = new ByteArrayOutputStream();
        ImageIO.write(img, "jpg", o);
        return o.toByteArray();
    }

    record Part(String name, String filename, String type, byte[] data) {}

    static final String B = "----nbaiTestBoundary7MA4YWxkTrZu0gW";

    static byte[] multipart(Part... parts) {
        ByteArrayOutputStream o = new ByteArrayOutputStream();
        try {
            for (Part p : parts) {
                o.write(("--" + B + "\r\nContent-Disposition: form-data; name=\"" + p.name() + "\""
                        + (p.filename() == null ? "" : "; filename=\"" + p.filename() + "\"") + "\r\n"
                        + (p.type() == null ? "" : "Content-Type: " + p.type() + "\r\n") + "\r\n").getBytes(StandardCharsets.UTF_8));
                o.write(p.data());
                o.write("\r\n".getBytes(StandardCharsets.UTF_8));
            }
            o.write(("--" + B + "--\r\n").getBytes(StandardCharsets.UTF_8));
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
        return o.toByteArray();
    }

    static byte[] imagePart(byte[] data) {
        return multipart(new Part("image", "page.png", "image/png", data));
    }

    String requestHead(String method, String path, String token, String contentType, String lengthHeader) {
        StringBuilder h = new StringBuilder(method + " " + path + " HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n");
        if (token != null) {
            h.append("Authorization: Bearer ").append(token).append("\r\n");
        }
        if (contentType != null) {
            h.append("Content-Type: ").append(contentType).append("\r\n");
        }
        if (lengthHeader != null) {
            h.append(lengthHeader).append("\r\n");
        }
        return h.append("\r\n").toString();
    }

    Socket connect() throws IOException {
        Socket s = new Socket(InetAddress.getLoopbackAddress(), server.port());
        s.setSoTimeout(15_000);
        return s;
    }

    /** Writes the bytes (a write failure after the server answered early is fine) and reads the whole response until the server closes. */
    Resp exchange(byte[]... chunks) throws IOException {
        try (Socket s = connect()) {
            try {
                OutputStream out = s.getOutputStream();
                for (byte[] c : chunks) {
                    out.write(c);
                    out.flush();
                }
            } catch (IOException earlyClose) {
                // the server may reject and close before reading everything
            }
            return readResponse(s);
        }
    }

    static Resp readResponse(Socket s) throws IOException {
        ByteArrayOutputStream all = new ByteArrayOutputStream();
        try {
            InputStream in = s.getInputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) {
                all.write(buf, 0, n);
            }
        } catch (IOException resetAfterResponse) {
            // keep whatever arrived
        }
        byte[] raw = all.toByteArray();
        String text = new String(raw, StandardCharsets.ISO_8859_1);
        int split = text.indexOf("\r\n\r\n");
        assertTrue(split > 0, "got an HTTP response, got " + raw.length + " bytes");
        String head = text.substring(0, split);
        int status = Integer.parseInt(head.substring(9, 12));
        byte[] body = new byte[raw.length - split - 4];
        System.arraycopy(raw, split + 4, body, 0, body.length);
        return new Resp(status, head, body);
    }

    Resp post(String token, byte[] body) throws IOException {
        return exchange(requestHead("POST", "/v1/ocr", token, "multipart/form-data; boundary=" + B, "Content-Length: " + body.length).getBytes(StandardCharsets.ISO_8859_1), body);
    }

    Resp get(String path) throws IOException {
        return exchange(requestHead("GET", path, null, null, null).getBytes(StandardCharsets.ISO_8859_1));
    }

    void assertError(Resp r, int status, String code) throws IOException {
        assertEquals(status, r.status(), new String(r.body(), StandardCharsets.UTF_8));
        assertEquals(code, r.code());
        assertTrue(r.json().path("requestId").asText().startsWith("req_"));
        assertNotNull(r.json().path("error").path("message").asText(null));
        assertFalse(new String(r.body(), StandardCharsets.UTF_8).contains(TOKEN));
    }

    void assertNoInference() {
        assertEquals(0, fake.calls.get(), "engine must not be invoked");
        assertEquals(0, decodes.get(), "image must not be decoded");
    }

    // ------------------------------------------------------------------------------------------------------------- health

    @Test
    void livenessAndReadinessAreMinimalAndNeverRunOcr() throws Exception {
        startReady();
        Resp live = get("/health/live");
        assertEquals(200, live.status());
        assertEquals("{\"status\":\"alive\"}", new String(live.body(), StandardCharsets.UTF_8));
        Resp ready = get("/health/ready");
        assertEquals(200, ready.status());
        assertEquals("{\"status\":\"ready\"}", new String(ready.body(), StandardCharsets.UTF_8));
        assertNoInference();
    }

    @Test
    void notReadyWhileLoadingThenReady_withDistinctNotReadyCode() throws Exception {
        CountDownLatch loading = new CountDownLatch(1);
        start(() -> {
            loading.await();
            return fake;
        });
        assertEquals(200, get("/health/live").status());
        Resp ready = get("/health/ready");
        assertEquals(503, ready.status());
        assertEquals("initializing", ready.json().path("reason").asText());
        assertError(post(TOKEN, imagePart(png(20, 20))), 503, "not_ready");
        loading.countDown();
        awaitReady();
        assertEquals(200, get("/health/ready").status());
        assertEquals(200, post(TOKEN, imagePart(png(20, 20))).status());
    }

    @Test
    void failedModelLoadKeepsOcrUnavailableWithoutRetryOrFallback() throws Exception {
        AtomicInteger attempts = new AtomicInteger();
        start(() -> {
            attempts.incrementAndGet();
            throw new OcrException("OCR setup invalid: checksum problems: rec.yml (checksum mismatch).");
        });
        for (int i = 0; i < 100 && server.host().state() == EngineHost.State.INITIALIZING; i++) {
            Thread.sleep(25);
        }
        Resp ready = get("/health/ready");
        assertEquals(503, ready.status());
        assertEquals("models_unavailable", ready.json().path("reason").asText());
        assertFalse(new String(ready.body(), StandardCharsets.UTF_8).contains("rec.yml"), "health leaks no details");
        assertEquals(200, get("/health/live").status(), "liveness is independent of models");
        assertError(post(TOKEN, imagePart(png(20, 20))), 503, "models_unavailable");
        Thread.sleep(300);
        assertEquals(1, attempts.get(), "no silent retry");
        assertNoInference();
    }

    // ------------------------------------------------------------------------------------------------------------- success paths

    @Test
    void recognizedPreservesWhitespaceNewlinesAndUnicodeExactly() throws Exception {
        String exact = "  héllo\r\nwörld   日本語 😀 \"q\" \\ \t\n\n";
        fake.text = () -> exact;
        startReady();
        Resp r = post(TOKEN, imagePart(png(40, 30)));
        assertEquals(200, r.status());
        assertEquals("application/json;charset=utf-8", r.header("Content-Type").toLowerCase().replace(" ", ""));
        assertEquals("recognized", r.json().path("outcome").asText());
        assertEquals(exact, r.json().path("rawText").asText());
        assertTrue(r.json().path("requestId").asText().startsWith("req_"));
        assertEquals(3, r.json().size(), "only requestId, outcome, rawText are public");
        assertEquals(1, fake.calls.get());
    }

    @Test
    void emptyEngineOutputIsNoTextAndWhitespaceOnlyIsNotTrimmed() throws Exception {
        fake.text = () -> "";
        startReady();
        Resp none = post(TOKEN, imagePart(png(40, 30)));
        assertEquals(200, none.status());
        assertEquals("no_text", none.json().path("outcome").asText());
        assertEquals("", none.json().path("rawText").asText());
        fake.text = () -> " \n";
        Resp ws = post(TOKEN, imagePart(png(40, 30)));
        assertEquals("recognized", ws.json().path("outcome").asText(), "classification never trims");
        assertEquals(" \n", ws.json().path("rawText").asText());
    }

    @Test
    void formatIsVerifiedFromContentNotFilenameOrDeclaredType() throws Exception {
        startReady();
        // A real JPEG labelled as .txt / text/plain is accepted ...
        assertEquals(200, post(TOKEN, multipart(new Part("image", "notes.txt", "text/plain", jpeg(40, 30)))).status());
        // ... a GIF labelled as .png / image/png is not.
        BufferedImage img = new BufferedImage(10, 10, BufferedImage.TYPE_INT_RGB);
        ByteArrayOutputStream gif = new ByteArrayOutputStream();
        ImageIO.write(img, "gif", gif);
        int callsBefore = fake.calls.get();
        assertError(post(TOKEN, multipart(new Part("image", "page.png", "image/png", gif.toByteArray()))), 415, "unsupported_image_format");
        assertError(post(TOKEN, multipart(new Part("image", "page.png", "image/png", "just text".getBytes()))), 415, "unsupported_image_format");
        assertEquals(callsBefore, fake.calls.get());
    }

    // ------------------------------------------------------------------------------------------------------------- 401 / 405 / 415 / 400

    @Test
    void missingOrWrongBearerIsRejectedBeforeAnyBodyIsReadOrDecoded() throws Exception {
        startReady();
        Resp none = post(null, imagePart(png(20, 20)));
        assertError(none, 401, "unauthorized");
        assertTrue(none.header("WWW-Authenticate").startsWith("Bearer"));
        Resp wrong = post("wrong-token-wrong-token-wrong", imagePart(png(20, 20)));
        assertError(wrong, 401, "unauthorized");
        assertTrue(wrong.header("WWW-Authenticate").contains("invalid_token"));
        assertFalse(wrong.headers().contains("wrong-token"), "credential is never echoed");
        Resp basic = exchange(requestHead("POST", "/v1/ocr", null, "multipart/form-data; boundary=" + B, "Content-Length: 0").replace("\r\n\r\n", "\r\nAuthorization: Basic dXNlcjpwYXNz\r\n\r\n").getBytes());
        assertError(basic, 401, "unauthorized");
        assertNoInference();
    }

    @Test
    void methodMediaTypeAndRouteErrors() throws Exception {
        startReady();
        Resp getOcr = exchange(requestHead("GET", "/v1/ocr", TOKEN, null, null).getBytes());
        assertError(getOcr, 405, "method_not_allowed");
        assertEquals("POST", getOcr.header("Allow"));
        Resp json = exchange(requestHead("POST", "/v1/ocr", TOKEN, "application/json", "Content-Length: 2").getBytes(), "{}".getBytes());
        assertError(json, 415, "unsupported_media_type");
        Resp nope = get("/v2/nothing");
        assertError(nope, 404, "not_found");
        assertNoInference();
    }

    @Test
    void multipartStructureErrorsAreBadRequests() throws Exception {
        startReady();
        byte[] p = png(20, 20);
        assertError(post(TOKEN, multipart()), 400, "invalid_parts"); // no parts at all
        assertError(post(TOKEN, multipart(new Part("file", "page.png", "image/png", p))), 400, "invalid_parts"); // wrong field name
        assertError(post(TOKEN, multipart(new Part("image", "a.png", "image/png", p), new Part("image", "b.png", "image/png", p))), 400, "invalid_parts"); // duplicate
        assertError(post(TOKEN, multipart(new Part("image", "a.png", "image/png", p), new Part("note", null, null, "x".getBytes()))), 400, "invalid_parts"); // unexpected
        assertError(post(TOKEN, multipart(new Part("image", null, null, p))), 400, "invalid_parts"); // not a file part
        assertError(post(TOKEN, multipart(new Part("image", "a.png", "image/png", new byte[0]))), 400, "empty_image");
        assertError(post(TOKEN, "this is not multipart at all".getBytes()), 400, "malformed_multipart");
        assertError(post(TOKEN, ("--" + B + "\r\nContent-Disposition: form-data; name=\"image\"; filename=\"a.png\"\r\n\r\ntruncated").getBytes()), 400, "malformed_multipart");
        assertNoInference();
    }

    @Test
    void corruptImageOfASupportedFormatIsBadRequestAndNeverReachesTheEngine() throws Exception {
        startReady();
        byte[] corrupt = new byte[200];
        System.arraycopy(png(20, 20), 0, corrupt, 0, 40); // valid signature + start of IHDR, then zeros
        assertError(post(TOKEN, imagePart(corrupt)), 400, "image_unreadable");
        byte[] truncatedJpeg = java.util.Arrays.copyOf(jpeg(60, 60), 200);
        Resp r = post(TOKEN, multipart(new Part("image", "a.jpg", "image/jpeg", truncatedJpeg)));
        assertTrue(r.status() == 400 || r.status() == 500, "truncated JPEG is rejected: " + r.status());
        assertEquals(0, fake.calls.get());
    }

    // ------------------------------------------------------------------------------------------------------------- 413

    @Test
    void declaredOversizeBodyIsRejectedWithoutReadingIt() throws Exception {
        startReady();
        Resp r = exchange(requestHead("POST", "/v1/ocr", TOKEN, "multipart/form-data; boundary=" + B, "Content-Length: " + (cfg.maxBodyBytes() + 1)).getBytes());
        assertError(r, 413, "request_too_large");
        assertNoInference();
    }

    @Test
    void bodyLimitIsEnforcedWhileReadingWhenThereIsNoContentLength() throws Exception {
        cfg = cfg.withBytes(40_000, 60_000);
        startReady();
        byte[] filler = new byte[200_000];
        byte[] body = multipart(new Part("image", "a.png", "image/png", filler));
        ByteArrayOutputStream chunked = new ByteArrayOutputStream();
        for (int off = 0; off < body.length; off += 16_384) {
            int n = Math.min(16_384, body.length - off);
            chunked.write((Integer.toHexString(n) + "\r\n").getBytes());
            chunked.write(body, off, n);
            chunked.write("\r\n".getBytes());
        }
        chunked.write("0\r\n\r\n".getBytes());
        Resp r = exchange(requestHead("POST", "/v1/ocr", TOKEN, "multipart/form-data; boundary=" + B, "Transfer-Encoding: chunked").getBytes(), chunked.toByteArray());
        assertError(r, 413, "request_too_large");
        assertNoInference();
        assertFalse(server.admission().occupied(), "slot released");
    }

    @Test
    void inaccurateContentLengthCannotBypassTheLimit() throws Exception {
        cfg = cfg.withBytes(40_000, 60_000);
        startReady();
        byte[] body = multipart(new Part("image", "a.png", "image/png", new byte[200_000]));
        // Claims a small body but really sends a large one.
        Resp r = exchange(requestHead("POST", "/v1/ocr", TOKEN, "multipart/form-data; boundary=" + B, "Content-Length: 1000").getBytes(), body);
        assertTrue(r.status() == 400 || r.status() == 413, "rejected, status " + r.status());
        assertNoInference();
    }

    @Test
    void fileLimitIsSeparateFromBodyLimit() throws Exception {
        cfg = cfg.withBytes(20_000, 200_000);
        startReady();
        Resp r = post(TOKEN, multipart(new Part("image", "a.png", "image/png", new byte[60_000])));
        assertEquals(413, r.status());
        assertTrue(r.code().equals("file_too_large") || r.code().equals("request_too_large"), r.code());
        assertNoInference();
    }

    @Test
    void smallEncodedImageOverThePixelLimitIsRejectedBeforeDecode() throws Exception {
        startReady();
        byte[] bomb = png(3000, 3000); // 9 MP, a few KB encoded
        assertTrue(bomb.length < 100_000, "encoded size " + bomb.length);
        assertError(post(TOKEN, imagePart(bomb)), 413, "image_pixels_exceeded");
        byte[] wide = png(5000, 10); // 50k pixels but too wide
        assertError(post(TOKEN, imagePart(wide)), 413, "image_dimensions_exceeded");
        byte[] bigJpeg = jpeg(2000, 1001); // 2,002,000 px
        assertError(post(TOKEN, multipart(new Part("image", "a.jpg", "image/jpeg", bigJpeg))), 413, "image_pixels_exceeded");
        assertNoInference(); // the adapter's decode() was never called for any of them
        // exactly at the limit is accepted
        assertEquals(200, post(TOKEN, imagePart(png(2000, 1000))).status());
        assertEquals(1, decodes.get());
    }

    // ------------------------------------------------------------------------------------------------------------- failures

    @Test
    void recognitionFailureIsASanitized500AndReleasesTheSlot() throws Exception {
        fake.fail = true;
        startReady();
        Resp r = post(TOKEN, imagePart(png(40, 30)));
        assertError(r, 500, "recognition_failed");
        String body = new String(r.body(), StandardCharsets.UTF_8);
        assertFalse(body.contains("private") || body.contains("secret") || body.contains("native"), "no internals: " + body);
        fake.fail = false;
        assertEquals(200, post(TOKEN, imagePart(png(40, 30))).status(), "slot recovered");
    }

    // ------------------------------------------------------------------------------------------------------------- serialization

    @Test
    void overlappingRequestIsRejectedAsBusyWithoutInvokingTheEngineAndAdmissionRecovers() throws Exception {
        fake.hold = new CountDownLatch(1);
        startReady();
        CompletableFuture<Resp> first = CompletableFuture.supplyAsync(() -> {
            try {
                return post(TOKEN, imagePart(png(40, 30)));
            } catch (IOException e) {
                throw new IllegalStateException(e);
            }
        });
        assertTrue(fake.entered.await(10, TimeUnit.SECONDS));
        Resp second = post(TOKEN, imagePart(png(40, 30)));
        assertError(second, 503, "busy");
        assertNotNull(second.header("Retry-After"));
        assertEquals(1, fake.calls.get(), "the busy request never reached the engine");
        assertEquals(1, decodes.get());
        assertEquals(200, get("/health/ready").status(), "an occupied slot does not make the service unready");
        fake.hold.countDown();
        assertEquals(200, first.get(10, TimeUnit.SECONDS).status());
        assertEquals(200, post(TOKEN, imagePart(png(40, 30))).status(), "admission recovered");
        assertEquals(1, fake.maxConcurrent.get(), "never more than one engine call at a time");
    }

    @Test
    void clientDisconnectDuringInferenceKeepsTheSlotUntilTheEngineReturns() throws Exception {
        fake.hold = new CountDownLatch(1);
        startReady();
        byte[] body = imagePart(png(40, 30));
        Socket s = connect();
        s.getOutputStream().write(requestHead("POST", "/v1/ocr", TOKEN, "multipart/form-data; boundary=" + B, "Content-Length: " + body.length).getBytes());
        s.getOutputStream().write(body);
        s.getOutputStream().flush();
        assertTrue(fake.entered.await(10, TimeUnit.SECONDS));
        s.close(); // the caller gives up while native work is running
        Thread.sleep(300);
        assertTrue(server.admission().occupied(), "slot still held: the engine call has not returned");
        assertError(post(TOKEN, imagePart(png(40, 30))), 503, "busy");
        assertEquals(1, fake.calls.get());
        fake.hold.countDown();
        for (int i = 0; i < 100 && server.admission().occupied(); i++) {
            Thread.sleep(50);
        }
        assertFalse(server.admission().occupied());
        assertEquals(200, post(TOKEN, imagePart(png(40, 30))).status());
        assertEquals(1, fake.maxConcurrent.get());
    }

    @Test
    void inferenceDeadlineAnswersTheCallerButDoesNotFreeTheSlotOrInterruptTheEngine() throws Exception {
        cfg = cfg.withDeadlines(5_000, 5_000, 400, 5_000);
        fake.hold = new CountDownLatch(1);
        startReady();
        assertError(post(TOKEN, imagePart(png(40, 30))), 503, "inference_timeout");
        assertTrue(server.admission().occupied(), "native work continues; slot stays occupied");
        assertError(post(TOKEN, imagePart(png(40, 30))), 503, "busy");
        assertEquals(1, fake.calls.get(), "a second native call cannot start while the first is running");
        assertFalse(fake.interrupted.get());
        fake.hold.countDown();
        for (int i = 0; i < 100 && server.admission().occupied(); i++) {
            Thread.sleep(50);
        }
        fake.hold = null;
        assertEquals(200, post(TOKEN, imagePart(png(40, 30))).status());
        assertEquals(1, fake.maxConcurrent.get());
    }

    @Test
    void longInferenceIsNotCutShortByTheNetworkIdleTimeout() throws Exception {
        cfg = cfg.withDeadlines(5_000, 400, 10_000, 5_000);
        fake.sleepMs = 1_500;
        startReady();
        assertEquals(200, post(TOKEN, imagePart(png(40, 30))).status());
    }

    @Test
    void slowUploadIsCutOffByTheReadDeadlineAndReleasesTheSlot() throws Exception {
        cfg = cfg.withDeadlines(600, 5_000, 10_000, 5_000);
        startReady();
        byte[] body = imagePart(png(40, 30));
        try (Socket s = connect()) {
            s.getOutputStream().write(requestHead("POST", "/v1/ocr", TOKEN, "multipart/form-data; boundary=" + B, "Content-Length: " + (body.length + 5_000)).getBytes());
            s.getOutputStream().write(body, 0, 60); // a few bytes, then silence
            s.getOutputStream().flush();
            long t0 = System.nanoTime();
            int read;
            try {
                read = s.getInputStream().read(new byte[1024]);
            } catch (IOException reset) {
                read = -1;
            }
            long ms = (System.nanoTime() - t0) / 1_000_000;
            assertTrue(ms < 4_000, "connection cut near the 600 ms deadline, took " + ms + " ms");
        }
        for (int i = 0; i < 100 && server.admission().occupied(); i++) {
            Thread.sleep(50);
        }
        assertFalse(server.admission().occupied(), "a stalled upload does not hold the slot");
        assertEquals(0, fake.calls.get());
        assertEquals(200, post(TOKEN, imagePart(png(40, 30))).status());
    }

    // ------------------------------------------------------------------------------------------------------------- shutdown

    @Test
    void shutdownRejectsNewWorkAndNeverClosesAnEngineThatIsInUse() throws Exception {
        cfg = cfg.withDeadlines(5_000, 5_000, 20_000, 10_000);
        fake.hold = new CountDownLatch(1);
        startReady();
        CompletableFuture<Resp> inFlight = CompletableFuture.supplyAsync(() -> {
            try {
                return post(TOKEN, imagePart(png(40, 30)));
            } catch (IOException e) {
                throw new IllegalStateException(e);
            }
        });
        assertTrue(fake.entered.await(10, TimeUnit.SECONDS));
        CompletableFuture<Void> stopping = CompletableFuture.runAsync(server::shutdown);
        for (int i = 0; i < 100 && server.host().state() != EngineHost.State.SHUTTING_DOWN; i++) {
            Thread.sleep(20);
        }
        assertError(post(TOKEN, imagePart(png(40, 30))), 503, "shutting_down");
        Resp ready = get("/health/ready");
        assertEquals(503, ready.status());
        assertEquals("shutting_down", ready.json().path("reason").asText());
        Thread.sleep(300);
        assertFalse(fake.closed.get(), "engine is not closed while a call is running");
        assertFalse(stopping.isDone(), "shutdown waits for the running call");
        fake.hold.countDown();
        assertEquals(200, inFlight.get(10, TimeUnit.SECONDS).status(), "the in-flight request still completes");
        stopping.get(15, TimeUnit.SECONDS);
        assertTrue(fake.closed.get(), "engine closed once idle");
        server = null;
    }

    @Test
    void shutdownGraceExpiryLeavesTheBusyEngineOpen() throws Exception {
        cfg = cfg.withDeadlines(5_000, 5_000, 20_000, 400);
        fake.hold = new CountDownLatch(1);
        startReady();
        CompletableFuture<Resp> inFlight = CompletableFuture.supplyAsync(() -> {
            try {
                return post(TOKEN, imagePart(png(40, 30)));
            } catch (Throwable e) { // the server stops while this call is in flight; losing the connection is expected
                return null;
            }
        });
        assertTrue(fake.entered.await(10, TimeUnit.SECONDS));
        server.shutdown();
        assertFalse(fake.closed.get(), "an in-use session is never closed, even after the grace period");
        fake.hold.countDown();
        inFlight.get(10, TimeUnit.SECONDS);
        server = null;
    }

    // ------------------------------------------------------------------------------------------------------------- logging

    @Test
    void logsContainNoTokenFilenameTextOrPaths() throws Exception {
        fake.text = () -> "SECRET-OCR-TEXT-98765";
        startReady();
        PrintStream original = System.out;
        ByteArrayOutputStream captured = new ByteArrayOutputStream();
        System.setOut(new PrintStream(captured, true, StandardCharsets.UTF_8));
        try {
            post(TOKEN, multipart(new Part("image", "private-name-4242.png", "image/png", png(40, 30))));
            post("wrong-wrong-wrong-wrong-wrong-0000", imagePart(png(40, 30)));
            post(TOKEN, imagePart("garbage".getBytes()));
            for (int i = 0; i < 100 && !captured.toString(StandardCharsets.UTF_8).contains("status=415"); i++) {
                Thread.sleep(20); // the access-log line is written just after the response
            }
        } finally {
            System.setOut(original);
        }
        String log = captured.toString(StandardCharsets.UTF_8);
        assertTrue(log.contains("status=200") && log.contains("status=401") && log.contains("status=415"), log);
        for (String forbidden : new String[] {TOKEN, "wrong-wrong", "private-name-4242", "SECRET-OCR-TEXT", "Bearer", tmp.toString()}) {
            assertFalse(log.contains(forbidden), "log must not contain " + forbidden);
        }
    }

    @Test
    void noUploadIsEverWrittenToDisk() throws Exception {
        startReady();
        assertEquals(200, post(TOKEN, imagePart(png(400, 300))).status());
        try (var files = Files.list(cfg.scratchDir())) {
            assertEquals(List.<Path>of(), new ArrayList<>(files.toList()), "scratch directory stays empty");
        }
    }

    @Test
    void protocolLevelErrorsComeBackAsTheJsonErrorShapeWithoutInternals() throws Exception {
        startReady();
        Resp bigHeader = exchange(("GET /health/live HTTP/1.1\r\nHost: x\r\nConnection: close\r\nX-Pad: " + "a".repeat(20_000) + "\r\n\r\n").getBytes());
        assertError(bigHeader, 431, "request_headers_too_large");
        assertTrue(bigHeader.header("Content-Type").startsWith("application/json"));
        assertFalse(new String(bigHeader.body(), StandardCharsets.UTF_8).contains("/health/live"), "the request URI is not echoed");
        Resp badLine = exchange("BREW /coffee HTTP/9.9\r\n\r\n".getBytes());
        assertEquals(505 == badLine.status() || badLine.status() == 400, true, "status " + badLine.status());
        assertTrue(badLine.header("Content-Type").startsWith("application/json"));
        assertFalse(new String(badLine.body(), StandardCharsets.UTF_8).contains("coffee"));
    }

    @Test
    void tokenFileMustHoldAStrongTokenOrStartupFailsClosed() throws Exception {
        Path f = tmp.resolve("weak");
        Files.writeString(f, "short\n");
        try {
            TokenAuth.fromFile(f);
            throw new AssertionError("weak token accepted");
        } catch (IOException expected) {
            assertTrue(expected.getMessage().contains("at least"));
        }
        try {
            TokenAuth.fromFile(tmp.resolve("does-not-exist"));
            throw new AssertionError("missing token file accepted");
        } catch (IOException expected) {
            assertFalse(expected.getMessage().contains(tmp.toString()));
        }
    }

    // ------------------------------------------------------------------------------------------------------------- jwt mode and quotas (local test issuer)

    ApiServer startWith(Authenticator a, Quota q) throws Exception {
        server = new ApiServer(cfg, a, q, () -> fake, bytes -> {
            decodes.incrementAndGet();
            return ApiImageDecoder.decode(bytes);
        });
        server.start();
        awaitReady();
        return server;
    }

    JwtAuth jwtAuth(JwtTestSupport t) throws Exception {
        Path jwks = tmp.resolve("jwks.json");
        JwtTestSupport.writeJwks(jwks, t.rsa, t.ec);
        return new JwtAuth(JwtTestSupport.ISS, JwtTestSupport.AUD, JwtTestSupport.SCOPE, jwks, 30, 30, 3600, 300, System::currentTimeMillis);
    }

    @Test
    void jwtModeAcceptsValidTokensAndRejectsEverythingElseBeforeTheBodyIsRead() throws Exception {
        JwtTestSupport t = new JwtTestSupport();
        startWith(jwtAuth(t), Quota.disabled());
        byte[] body = imagePart(png(40, 30));
        Resp ok = post(t.rsaToken(JwtTestSupport.claims("alice", 300).build()), body);
        assertEquals(200, ok.status());
        assertEquals(1, fake.calls.get());
        assertError(post(null, body), 401, "unauthorized");
        assertError(post(TOKEN, body), 401, "unauthorized");                                       // the staging token is not accepted in jwt mode
        assertError(post(t.rsaToken(JwtTestSupport.claims("alice", -300).build()), body), 401, "unauthorized");   // expired
        assertError(post(t.rsaToken(JwtTestSupport.claims("alice", 300).audience("someone-else").build()), body), 401, "unauthorized");
        Resp scope = post(t.rsaToken(JwtTestSupport.claims("alice", 300).claim("scope", "openid").build()), body);
        assertError(scope, 403, "insufficient_scope");
        assertTrue(scope.header("WWW-Authenticate").contains("insufficient_scope"));
        assertEquals(1, fake.calls.get(), "rejected credentials never reach the engine");
        assertEquals(1, decodes.get());
    }

    @Test
    void callerIdentityComesFromTheValidatedTokenNotFromRequestHeaders() throws Exception {
        JwtTestSupport t = new JwtTestSupport();
        startWith(jwtAuth(t), new Quota(2, 60_000, 100, System::currentTimeMillis));
        String alice = t.rsaToken(JwtTestSupport.claims("alice", 300).build());
        byte[] body = imagePart(png(40, 30));
        for (String spoof : new String[] {"X-User: bob", "X-Forwarded-User: carol", "X-Caller-Id: dave"}) {
            Resp r = exchange((requestHead("POST", "/v1/ocr", alice, "multipart/form-data; boundary=" + B, "Content-Length: " + body.length).replace("\r\n\r\n", "\r\n" + spoof + "\r\n\r\n")).getBytes(StandardCharsets.ISO_8859_1), body);
            if (spoof.startsWith("X-User")) {
                assertEquals(200, r.status());
            } else if (spoof.startsWith("X-Forwarded")) {
                assertEquals(200, r.status());
            } else {
                assertError(r, 429, "quota_exceeded"); // three requests as alice, whatever the headers claim
            }
        }
    }

    @Test
    void quotaReturns429WithRetryAfterIsolatesCallersAndRecoversWithoutTouchingTheEngine() throws Exception {
        JwtTestSupport t = new JwtTestSupport();
        java.util.concurrent.atomic.AtomicLong clock = new java.util.concurrent.atomic.AtomicLong(System.currentTimeMillis());
        startWith(jwtAuth(t), new Quota(3, 60_000, 100, clock::get));
        String alice = t.rsaToken(JwtTestSupport.claims("alice", 3000).build());
        String bob = t.ecToken(JwtTestSupport.claims("bob", 3000).build());
        byte[] body = imagePart(png(40, 30));
        for (int i = 0; i < 3; i++) {
            assertEquals(200, post(alice, body).status());
        }
        int callsBefore = fake.calls.get();
        int decodesBefore = decodes.get();
        Resp limited = post(alice, body);
        assertError(limited, 429, "quota_exceeded");
        assertNotNull(limited.header("Retry-After"));
        assertTrue(Integer.parseInt(limited.header("Retry-After")) >= 1 && Integer.parseInt(limited.header("Retry-After")) <= 60);
        assertEquals(callsBefore, fake.calls.get(), "a 429 never reaches the engine");
        assertEquals(decodesBefore, decodes.get(), "a 429 never decodes the image");
        assertEquals(200, post(bob, body).status(), "another caller is unaffected");
        clock.addAndGet(61_000);
        assertEquals(200, post(alice, body).status(), "quota recovered after the window");
    }

    @Test
    void everyAuthenticatedAttemptCountsAndQuotaIsDistinctFromBusy() throws Exception {
        JwtTestSupport t = new JwtTestSupport();
        startWith(jwtAuth(t), new Quota(3, 60_000, 100, System::currentTimeMillis));
        String alice = t.rsaToken(JwtTestSupport.claims("alice", 3000).build());
        String bob = t.rsaToken(JwtTestSupport.claims("bob", 3000).build());
        // two malformed attempts (wrong media type) already consume alice's units
        for (int i = 0; i < 2; i++) {
            assertError(exchange(requestHead("POST", "/v1/ocr", alice, "application/json", "Content-Length: 2").getBytes(), "{}".getBytes()), 415, "unsupported_media_type");
        }
        fake.hold = new CountDownLatch(1);
        CompletableFuture<Resp> first = CompletableFuture.supplyAsync(() -> {
            try {
                return post(alice, imagePart(png(40, 30)));
            } catch (IOException e) {
                throw new IllegalStateException(e);
            }
        });
        assertTrue(fake.entered.await(10, TimeUnit.SECONDS));
        assertError(post(alice, imagePart(png(40, 30))), 429, "quota_exceeded");   // alice is out of quota: 429, not 503
        assertError(post(bob, imagePart(png(40, 30))), 503, "busy");                // bob has quota but the engine slot is taken: 503
        assertEquals(1, fake.calls.get());
        fake.hold.countDown();
        assertEquals(200, first.get(10, TimeUnit.SECONDS).status());
    }

    @Test
    void concurrentRequestsFromOneCallerConsumeExactlyTheQuota() throws Exception {
        JwtTestSupport t = new JwtTestSupport();
        startWith(jwtAuth(t), new Quota(5, 60_000, 100, System::currentTimeMillis));
        String alice = t.rsaToken(JwtTestSupport.claims("alice", 3000).build());
        byte[] body = imagePart(png(40, 30));
        List<CompletableFuture<Resp>> all = new ArrayList<>();
        for (int i = 0; i < 20; i++) {
            all.add(CompletableFuture.supplyAsync(() -> {
                try {
                    return post(alice, body);
                } catch (IOException e) {
                    throw new IllegalStateException(e);
                }
            }));
        }
        int ok = 0;
        int busy = 0;
        int limited = 0;
        for (CompletableFuture<Resp> f : all) {
            Resp r = f.get(30, TimeUnit.SECONDS);
            if (r.status() == 200) {
                ok++;
            } else if (r.status() == 429) {
                limited++;
            } else {
                assertEquals("busy", r.code());
                busy++;
            }
        }
        assertEquals(5, ok + busy, "exactly the quota reached admission");
        assertEquals(15, limited);
        assertEquals(ok, fake.calls.get());
        assertEquals(1, fake.maxConcurrent.get());
    }
}
