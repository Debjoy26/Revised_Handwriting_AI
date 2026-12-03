package notebookai.api;

import java.awt.image.BufferedImage;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import javax.imageio.ImageIO;
import notebookai.ocr.OcrException;
import notebookai.ocr.PixelImage;

/**
 * The API's image decoder: {@code ImageIO} decode, conversion to true BGR with Java2D (transparent pixels over black, gray/indexed through Java2D),
 * then the EXIF orientation permutation. It mirrors the desktop adapter's {@code decode(byte[])} step for step but reads the orientation with
 * {@link ExifOrientation} instead of metadata-extractor. Bit-for-bit parity with the desktop adapter is verified by tests (all EXIF tags in both
 * byte orders, PNG eXIf, the public fixtures and a real EXIF-rotated photo).
 */
final class ApiImageDecoder {
    private ApiImageDecoder() {}

    static PixelImage decode(byte[] data) throws OcrException, IOException {
        BufferedImage img;
        try (InputStream in = new ByteArrayInputStream(data)) {
            img = ImageIO.read(in);
        }
        if (img == null) {
            throw new OcrException("Unreadable or corrupt image data.");
        }
        int orientation = ExifOrientation.read(data);
        if (img.getType() != BufferedImage.TYPE_3BYTE_BGR) {
            BufferedImage bgrImg = new BufferedImage(img.getWidth(), img.getHeight(), BufferedImage.TYPE_3BYTE_BGR);
            bgrImg.getGraphics().drawImage(img, 0, 0, null);
            img = bgrImg;
        }
        int w = img.getWidth();
        int h = img.getHeight();
        byte[] bgr = new byte[PixelImage.byteLength(w, h)];
        // Raster.getDataElements returns bytes in BAND order (R,G,B for TYPE_3BYTE_BGR); swap so the buffer is true BGR like cv2.imread.
        img.getRaster().getDataElements(0, 0, w, h, bgr);
        for (int i = 0; i < bgr.length; i += 3) {
            byte r = bgr[i];
            bgr[i] = bgr[i + 2];
            bgr[i + 2] = r;
        }
        return PixelImage.wrapBgr(bgr, w, h).withExifOrientation(orientation);
    }
}
