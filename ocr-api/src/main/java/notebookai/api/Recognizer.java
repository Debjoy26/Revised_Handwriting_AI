package notebookai.api;

import notebookai.ocr.OcrException;
import notebookai.ocr.PixelImage;

/** The one thing the API needs from the OCR engine; the production implementation delegates to {@code OcrEngine}, tests substitute a fake. */
public interface Recognizer extends AutoCloseable {
    /** Raw engine text, exactly as {@code OcrResult.combinedText()} returns it. */
    String recognize(PixelImage image) throws OcrException;

    @Override
    void close();
}
