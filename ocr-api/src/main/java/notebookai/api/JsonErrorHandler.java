package notebookai.api;

import java.nio.ByteBuffer;
import org.eclipse.jetty.http.HttpHeader;
import org.eclipse.jetty.http.HttpStatus;
import org.eclipse.jetty.server.Request;
import org.eclipse.jetty.server.Response;
import org.eclipse.jetty.server.handler.ErrorHandler;
import org.eclipse.jetty.util.Callback;

/**
 * Errors raised by the HTTP layer itself, before any servlet runs (oversized header, bad request line, unknown HTTP version, ...), use the same JSON
 * error shape as every other error. Nothing from the request (URI, headers) is echoed and no stack trace or Jetty detail is rendered.
 */
final class JsonErrorHandler extends ErrorHandler {
    @Override
    public boolean handle(Request request, Response response, Callback callback) {
        int status = response.getStatus();
        String id = ApiServer.newRequestId();
        String code = switch (status) {
            case 408 -> "request_timeout";
            case 413 -> "request_too_large";
            case 414 -> "uri_too_long";
            case 431 -> "request_headers_too_large";
            case 404 -> "not_found";
            default -> status >= 500 ? "http_error" : "bad_request";
        };
        String phrase = HttpStatus.getMessage(status);
        byte[] body = Json.error(id, code, phrase == null ? "The request could not be processed." : phrase);
        response.getHeaders().put(HttpHeader.CONTENT_TYPE, "application/json;charset=utf-8");
        response.getHeaders().put(HttpHeader.CACHE_CONTROL, "no-store");
        response.getHeaders().put("X-Request-Id", id);
        response.write(true, ByteBuffer.wrap(body), callback);
        AccessLog.request(id, "-", "protocol-error", status, 0, code);
        return true;
    }
}
