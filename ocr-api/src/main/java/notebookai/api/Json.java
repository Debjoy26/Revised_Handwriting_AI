package notebookai.api;

import com.fasterxml.jackson.core.JsonFactory;
import com.fasterxml.jackson.core.JsonGenerator;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;

/** JSON bodies written with Jackson's generator (correct escaping for control characters, surrogate pairs and U+2028/2029); UTF-8, no pretty printing. */
final class Json {
    private static final JsonFactory FACTORY = new JsonFactory();

    private Json() {}

    static byte[] success(String requestId, String outcome, String rawText) {
        return build(g -> {
            g.writeStringField("requestId", requestId);
            g.writeStringField("outcome", outcome);
            g.writeStringField("rawText", rawText);
        });
    }

    static byte[] error(String requestId, String code, String message) {
        return build(g -> {
            g.writeStringField("requestId", requestId);
            g.writeObjectFieldStart("error");
            g.writeStringField("code", code);
            g.writeStringField("message", message);
            g.writeEndObject();
        });
    }

    static byte[] status(String status, String reason) {
        return build(g -> {
            g.writeStringField("status", status);
            if (reason != null) {
                g.writeStringField("reason", reason);
            }
        });
    }

    private interface Body {
        void write(JsonGenerator g) throws IOException;
    }

    private static byte[] build(Body body) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        try (JsonGenerator g = FACTORY.createGenerator(out, com.fasterxml.jackson.core.JsonEncoding.UTF8)) {
            g.writeStartObject();
            body.write(g);
            g.writeEndObject();
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
        return out.toByteArray();
    }

    static String utf8(byte[] b) {
        return new String(b, StandardCharsets.UTF_8);
    }
}
