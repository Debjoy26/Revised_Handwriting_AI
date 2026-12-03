package notebookai.api;

import jakarta.servlet.MultipartConfigElement;
import jakarta.servlet.http.HttpServlet;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.nio.file.Files;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import notebookai.ocr.PixelImage;
import org.eclipse.jetty.ee10.servlet.ServletContextHandler;
import org.eclipse.jetty.ee10.servlet.ServletContextRequest;
import org.eclipse.jetty.ee10.servlet.ServletHolder;
import org.eclipse.jetty.server.HttpConfiguration;
import org.eclipse.jetty.server.HttpConnectionFactory;
import org.eclipse.jetty.server.Server;
import org.eclipse.jetty.server.ServerConnector;
import org.eclipse.jetty.util.thread.QueuedThreadPool;

/** Wires Jetty, the engine host, the single inference slot and the single inference thread. */
final class ApiServer {
    /** Decodes encoded image bytes to engine pixels (production: the unmodified desktop adapter, EXIF applied). */
    interface ImageDecoder {
        PixelImage decode(byte[] data) throws Exception;
    }

    private final ApiConfig cfg;
    private final Authenticator auth;
    private final Quota quota;
    private final EngineHost host = new EngineHost();
    private final Admission admission = new Admission();
    private final ImageDecoder decoder;
    private final EngineHost.Factory factory;
    private final ExecutorService inferencePool = Executors.newSingleThreadExecutor(r -> new Thread(r, "nbai-inference"));
    private final ScheduledExecutorService scheduler = Executors.newSingleThreadScheduledExecutor(r -> {
        Thread t = new Thread(r, "nbai-watchdog");
        t.setDaemon(true);
        return t;
    });
    private Server server;
    private ServerConnector connector;

    ApiServer(ApiConfig cfg, Authenticator auth, EngineHost.Factory factory, ImageDecoder decoder) {
        this(cfg, auth, Quota.disabled(), factory, decoder);
    }

    ApiServer(ApiConfig cfg, Authenticator auth, Quota quota, EngineHost.Factory factory, ImageDecoder decoder) {
        this.cfg = cfg;
        this.auth = auth;
        this.quota = quota;
        this.factory = factory;
        this.decoder = decoder;
    }

    ApiConfig config() { return cfg; }
    Authenticator auth() { return auth; }
    Quota quota() { return quota; }
    EngineHost host() { return host; }
    Admission admission() { return admission; }
    ImageDecoder decoder() { return decoder; }
    ExecutorService inferencePool() { return inferencePool; }
    ScheduledExecutorService scheduler() { return scheduler; }

    static String newRequestId() {
        return "req_" + UUID.randomUUID().toString().replace("-", "");
    }

    void start() throws Exception {
        Files.createDirectories(cfg.scratchDir()); // dedicated scratch location; valid uploads never reach it (memory threshold = file limit)
        QueuedThreadPool pool = new QueuedThreadPool(16, 4);
        pool.setName("nbai-http");
        server = new Server(pool);
        HttpConfiguration http = new HttpConfiguration();
        http.setSendServerVersion(false);
        http.setSendDateHeader(true);
        http.setRequestHeaderSize(8192);
        connector = new ServerConnector(server, 1, 1, new HttpConnectionFactory(http));
        connector.setHost(cfg.bind());
        connector.setPort(cfg.port());
        connector.setIdleTimeout(cfg.idleTimeoutMs());
        server.addConnector(connector);

        ServletContextHandler ctx = new ServletContextHandler("/");
        ServletHolder ocr = new ServletHolder(new OcrServlet(this));
        ocr.getRegistration().setMultipartConfig(new MultipartConfigElement(
                cfg.scratchDir().toString(), cfg.maxFileBytes(), cfg.maxBodyBytes(), (int) cfg.maxFileBytes()));
        ctx.addServlet(ocr, "/v1/ocr");
        ctx.addServlet(new ServletHolder(new HealthServlet(this, false)), "/health/live");
        ctx.addServlet(new ServletHolder(new HealthServlet(this, true)), "/health/ready");
        ctx.addServlet(new ServletHolder(new HttpServlet() {
            @Override
            protected void service(HttpServletRequest req, HttpServletResponse resp) throws IOException {
                String id = newRequestId();
                resp.setHeader("X-Request-Id", id);
                OcrServlet.writeJson(resp, 404, Json.error(id, "not_found", "No such endpoint."));
                AccessLog.request(id, req.getMethod(), "unmatched", 404, 0, "not_found");
            }
        }), "/");
        server.setErrorHandler(new JsonErrorHandler());
        server.setHandler(ctx);
        server.start();
        host.start(factory, AccessLog::event);
    }

    int port() { return connector.getLocalPort(); }

    /** Drops the connection of a request whose upload is too slow (the blocked read fails; the slot is then released by the request thread). */
    void abortConnection(HttpServletRequest req) {
        try {
            ServletContextRequest.getServletContextRequest(req).getConnectionMetaData().getConnection().getEndPoint().close();
        } catch (Throwable ignored) {
            // best effort
        }
    }

    /**
     * Graceful shutdown: refuse new work, wait (up to the grace period) for the running engine call to return, close the engine ONLY if it was
     * idle, then stop the HTTP server. An engine call cannot be cancelled, so if it does not return in time the engine is deliberately left open.
     */
    void shutdown() {
        host.beginShutdown();
        boolean drained = false;
        try {
            drained = admission.drain(cfg.shutdownGraceMs());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
        try {
            server.setStopTimeout(5_000);
            server.stop();
        } catch (Exception ignored) {
            // stopping anyway
        }
        inferencePool.shutdown();
        if (drained) {
            host.closeEngine();
            AccessLog.event("shutdown complete: engine closed");
        } else {
            AccessLog.event("shutdown: a recognition call is still running; the engine was NOT closed");
        }
        scheduler.shutdownNow();
    }
}
