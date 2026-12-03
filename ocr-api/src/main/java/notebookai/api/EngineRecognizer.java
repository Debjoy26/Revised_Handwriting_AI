package notebookai.api;

import java.nio.file.Files;
import java.nio.file.Path;
import notebookai.ocr.ModelAssets;
import notebookai.ocr.OcrEngine;
import notebookai.ocr.OcrException;
import notebookai.ocr.PixelImage;

/** Production {@link Recognizer}: the unmodified engine, opened from checksum-verified models. No recognition logic lives here. */
final class EngineRecognizer implements Recognizer {
    private final OcrEngine engine;

    private EngineRecognizer(OcrEngine engine) {
        this.engine = engine;
    }

    /** Verifies every model checksum (done by {@code OcrEngine.open}), then creates the native sessions. Never falls back to other assets. */
    static Recognizer open(Path modelsDir) throws OcrException {
        if (!Files.isDirectory(modelsDir)) {
            throw new OcrException("models directory not found (mount the verified models read-only)");
        }
        return new EngineRecognizer(OcrEngine.open(ModelAssets.fromDirectory(modelsDir.toFile())));
    }

    @Override
    public String recognize(PixelImage image) throws OcrException {
        return engine.recognize(image).combinedText();
    }

    @Override
    public void close() {
        engine.close();
    }
}
