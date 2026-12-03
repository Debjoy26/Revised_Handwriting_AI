package notebookai.api;

import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServlet;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import jakarta.servlet.http.Part;
import java.io.IOException;
import java.io.InputStream;
import java.util.Collection;
import java.util.Locale;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Future;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import notebookai.ocr.PixelImage;

/**
 * POST /v1/ocr. Order of work (each step is cheap and happens BEFORE the next, more expensive one):
 * 1 bearer credential, 2 readiness, 3 request media type, 4 declared Content-Length, 5 the single inference slot (non-blocking), and only then
 * 6 reading and parsing the body (bounded in memory, never spooled), 7 part rules, 8 encoded-image inspection (format, dimensions, pixels),
 * 9 decode + recognition on the single inference thread. The slot is released when the engine call actually returns, never earlier.
 */
final class OcrServlet extends HttpServlet {
    private final ApiServer api;

    OcrServlet(ApiServer api) {
        this.api = api;
    }

    @Override
    protected void service(HttpServletRequest req, HttpServletResponse resp) throws IOException {
        String id = ApiServer.newRequestId();
        long t0 = System.nanoTime();
        int status = 200;
        String code = null;
        String reason = null;
        resp.setHeader("X-Request-Id", id);
        resp.setHeader("Cache-Control", "no-store");
        Admission.Permit permit = null;
        try {
            try {
                if (!"POST".equals(req.getMethod())) {
                    resp.setHeader("Allow", "POST");
                    throw new ApiException(405, "method_not_allowed", "Use POST.");
                }
                permit = admit(req);
                String text = process(req, permit);
                byte[] body = Json.success(id, text.isEmpty() ? "no_text" : "recognized", text);
                writeJson(resp, 200, body);
            } catch (ApiException e) {
                status = e.status();
                code = e.code();
                reason = e.logReason();
                if (e.challenge() != null) {
                    resp.setHeader("WWW-Authenticate", e.challenge());
                }
                if (e.retryAfterSeconds() != null) {
                    resp.setHeader("Retry-After", String.valueOf(e.retryAfterSeconds()));
                }
                if (status >= 400 && status != 405) {
                    resp.setHeader("Connection", "close"); // the request body may be unread: do not keep the connection
                }
                writeJson(resp, status, Json.error(id, e.code(), e.getMessage()));
            }
        } catch (Throwable t) { // sanitized: no stack trace, no native message, no input
            status = 500;
            code = "internal_error";
            try {
                if (!resp.isCommitted()) {
                    resp.reset();
                    resp.setHeader("X-Request-Id", id);
                    resp.setHeader("Connection", "close");
                    writeJson(resp, 500, Json.error(id, "internal_error", "The request could not be processed."));
                }
            } catch (Throwable ignored) {
                // client gone
            }
        } finally {
            if (permit != null && !permit.handedOff()) {
                permit.release();
            }
            Object c = req.getAttribute("nbai.caller");
            AccessLog.request(id, req.getMethod(), "/v1/ocr", status, (System.nanoTime() - t0) / 1_000_000, code,
                    (reason == null ? "" : " reason=" + reason) + (c instanceof Caller cl ? " caller=" + cl.logLabel() : ""));
        }
    }

    /** Steps 1-5. Returns the held slot. */
    private Admission.Permit admit(HttpServletRequest req) throws ApiException {
        Caller caller = api.auth().authenticate(req.getHeader("Authorization"));
        req.setAttribute("nbai.caller", caller);
        switch (api.host().state()) {
            case READY -> { }
            case SHUTTING_DOWN -> throw new ApiException(503, "shutting_down", "The service is shutting down.", null, 5);
            case FAILED -> throw new ApiException(503, "models_unavailable", "OCR is unavailable: the models could not be loaded.", null, 60);
            default -> throw new ApiException(503, "not_ready", "The service is starting; try again shortly.", null, 5);
        }
        // Per-caller quota: after authentication and readiness, BEFORE any media-type check, slot or body read.
        api.quota().consume(caller.id());
        String ct = req.getContentType();
        if (ct == null || !ct.toLowerCase(Locale.ROOT).startsWith("multipart/form-data")) {
            throw new ApiException(415, "unsupported_media_type", "The request must be multipart/form-data.");
        }
        long declared = req.getContentLengthLong();
        if (declared > api.config().maxBodyBytes()) {
            throw new ApiException(413, "request_too_large", "The request body exceeds " + api.config().maxBodyBytes() + " bytes.");
        }
        Admission.Permit permit = api.admission().tryAcquire();
        if (permit == null) {
            throw new ApiException(503, "busy", "Another page is being recognized; retry shortly.", null, 2);
        }
        return permit;
    }

    /** Steps 6-9, with the slot held. */
    private String process(HttpServletRequest req, Admission.Permit permit) throws ApiException {
        ApiConfig cfg = api.config();
        byte[] bytes = readImagePart(req);
        ImageInspector.inspect(bytes, cfg);

        Admission.Permit owned = permit;
        java.util.concurrent.Callable<String> task = () -> {
            try {
                PixelImage px;
                try {
                    px = api.decoder().decode(bytes);
                } catch (Exception e) {
                    throw new ApiException(400, "image_unreadable", "The image could not be read.");
                }
                try {
                    return api.host().recognizer().recognize(px);
                } catch (Exception | LinkageError e) {
                    throw new ApiException(500, "recognition_failed", "The image could not be recognized.");
                }
            } finally {
                owned.release(); // the slot is freed only when the engine call has really returned
            }
        };
        Future<String> future;
        owned.handOff();
        try {
            future = api.inferencePool().submit(task);
        } catch (RejectedExecutionException e) {
            owned.release();
            throw new ApiException(503, "shutting_down", "The service is shutting down.", null, 5);
        }
        try {
            return future.get(cfg.inferenceDeadlineMs(), TimeUnit.MILLISECONDS);
        } catch (TimeoutException e) {
            // Native inference cannot be cancelled: the task keeps running and keeps the slot until it returns.
            throw new ApiException(503, "inference_timeout", "Recognition took too long; retry shortly.", null, 5);
        } catch (ExecutionException e) {
            if (e.getCause() instanceof ApiException ae) {
                throw ae;
            }
            throw new ApiException(500, "recognition_failed", "The image could not be recognized.");
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new ApiException(503, "shutting_down", "The service is shutting down.", null, 5);
        }
    }

    private byte[] readImagePart(HttpServletRequest req) throws ApiException {
        ApiConfig cfg = api.config();
        AtomicBoolean deadlineHit = new AtomicBoolean();
        ScheduledFuture<?> watchdog = api.scheduler().schedule(() -> {
            deadlineHit.set(true);
            api.abortConnection(req);
        }, cfg.readDeadlineMs(), TimeUnit.MILLISECONDS);
        Collection<Part> parts;
        try {
            parts = req.getParts();
        } catch (IOException | ServletException | RuntimeException e) {
            if (deadlineHit.get()) {
                throw new ApiException(408, "request_timeout", "The upload was too slow.");
            }
            if (isTooLarge(e)) {
                throw new ApiException(413, "request_too_large", "The request exceeds the size limit.");
            }
            throw new ApiException(400, "malformed_multipart", "The multipart body is malformed.");
        } finally {
            watchdog.cancel(false);
        }
        try {
            if (parts.size() != 1) {
                throw new ApiException(400, "invalid_parts", "Send exactly one file part named 'image'.");
            }
            Part part = parts.iterator().next();
            if (!"image".equals(part.getName()) || part.getSubmittedFileName() == null) {
                throw new ApiException(400, "invalid_parts", "Send exactly one file part named 'image'.");
            }
            if (part.getSize() > cfg.maxFileBytes()) {
                throw new ApiException(413, "file_too_large", "The image file exceeds " + cfg.maxFileBytes() + " bytes.");
            }
            try (InputStream in = part.getInputStream()) {
                byte[] data = in.readNBytes((int) cfg.maxFileBytes() + 1);
                if (data.length > cfg.maxFileBytes()) {
                    throw new ApiException(413, "file_too_large", "The image file exceeds " + cfg.maxFileBytes() + " bytes.");
                }
                if (data.length == 0) {
                    throw new ApiException(400, "empty_image", "The image part is empty.");
                }
                return data;
            } catch (IOException e) {
                throw new ApiException(400, "malformed_multipart", "The multipart body is malformed.");
            }
        } finally {
            for (Part p : parts) {
                try {
                    p.delete();
                } catch (IOException ignored) {
                    // nothing was spooled (in-memory threshold = file limit)
                }
            }
        }
    }

    private static boolean isTooLarge(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof org.eclipse.jetty.http.BadMessageException b && b.getCode() == 413) {
                return true;
            }
            String m = c.getMessage();
            if (m != null && (m.contains("exceed") || m.contains("too large") || m.contains("max"))) {
                return true;
            }
        }
        return false;
    }

    static void writeJson(HttpServletResponse resp, int status, byte[] body) throws IOException {
        resp.setStatus(status);
        resp.setContentType("application/json");
        resp.setCharacterEncoding("UTF-8");
        resp.setContentLength(body.length);
        resp.getOutputStream().write(body);
    }
}
