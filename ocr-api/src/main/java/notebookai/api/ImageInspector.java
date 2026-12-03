package notebookai.api;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.util.Iterator;
import javax.imageio.ImageIO;
import javax.imageio.ImageReader;
import javax.imageio.stream.ImageInputStream;

/**
 * Looks at the ENCODED image only: verifies the real format (magic bytes AND the ImageIO reader that claims it, never a filename or declared MIME
 * type) and reads width/height from the header. Nothing is decoded and no raster is allocated, so limits are enforced before the expensive step.
 */
final class ImageInspector {
    private ImageInspector() {}

    record Info(String format, int width, int height) {}

    static Info inspect(byte[] data, ApiConfig cfg) throws ApiException {
        String magic = magicFormat(data);
        if (magic == null) {
            throw new ApiException(415, "unsupported_image_format", "Only JPEG and PNG images are supported.");
        }
        int w;
        int h;
        try (ImageInputStream in = ImageIO.createImageInputStream(new ByteArrayInputStream(data))) {
            Iterator<ImageReader> readers = ImageIO.getImageReaders(in);
            if (!readers.hasNext()) {
                throw new ApiException(400, "image_unreadable", "The image could not be read.");
            }
            ImageReader reader = readers.next();
            try {
                String name = reader.getFormatName().toLowerCase(java.util.Locale.ROOT);
                if (!(magic.equals("jpeg") && name.equals("jpeg")) && !(magic.equals("png") && name.equals("png"))) {
                    throw new ApiException(415, "unsupported_image_format", "Only JPEG and PNG images are supported.");
                }
                reader.setInput(in, true, true);
                w = reader.getWidth(0);
                h = reader.getHeight(0);
            } finally {
                reader.dispose();
            }
        } catch (IOException | RuntimeException e) {
            throw new ApiException(400, "image_unreadable", "The image could not be read.");
        }
        if (w <= 0 || h <= 0) {
            throw new ApiException(400, "image_unreadable", "The image could not be read.");
        }
        if (w > cfg.maxSide() || h > cfg.maxSide()) {
            throw new ApiException(413, "image_dimensions_exceeded", "Image width and height must not exceed " + cfg.maxSide() + " pixels.");
        }
        if ((long) w * (long) h > cfg.maxPixels()) { // long arithmetic: both factors are <= maxSide, but never rely on it
            throw new ApiException(413, "image_pixels_exceeded", "The image must not exceed " + cfg.maxPixels() + " pixels in total.");
        }
        return new Info(magic, w, h);
    }

    private static String magicFormat(byte[] d) {
        if (d.length >= 3 && (d[0] & 0xFF) == 0xFF && (d[1] & 0xFF) == 0xD8 && (d[2] & 0xFF) == 0xFF) {
            return "jpeg";
        }
        byte[] png = {(byte) 0x89, 'P', 'N', 'G', 0x0D, 0x0A, 0x1A, 0x0A};
        if (d.length >= png.length) {
            for (int i = 0; i < png.length; i++) {
                if (d[i] != png[i]) {
                    return null;
                }
            }
            return "png";
        }
        return null;
    }
}
