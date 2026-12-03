package notebookai.api;

import jakarta.servlet.http.HttpServlet;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;

/** GET /health/live (process is up; never runs OCR) and GET /health/ready (verified models loaded and the engine session open). Minimal, unauthenticated. */
final class HealthServlet extends HttpServlet {
    private final ApiServer api;
    private final boolean ready;

    HealthServlet(ApiServer api, boolean ready) {
        this.api = api;
        this.ready = ready;
    }

    @Override
    protected void service(HttpServletRequest req, HttpServletResponse resp) throws IOException {
        resp.setHeader("Cache-Control", "no-store");
        if (!"GET".equals(req.getMethod())) {
            resp.setHeader("Allow", "GET");
            OcrServlet.writeJson(resp, 405, Json.status("error", "method_not_allowed"));
            return;
        }
        if (!ready) {
            OcrServlet.writeJson(resp, 200, Json.status("alive", null));
            return;
        }
        switch (api.host().state()) {
            case READY -> OcrServlet.writeJson(resp, 200, Json.status("ready", null));
            case FAILED -> OcrServlet.writeJson(resp, 503, Json.status("not_ready", "models_unavailable"));
            case SHUTTING_DOWN -> OcrServlet.writeJson(resp, 503, Json.status("not_ready", "shutting_down"));
            default -> OcrServlet.writeJson(resp, 503, Json.status("not_ready", "initializing"));
        }
    }
}
