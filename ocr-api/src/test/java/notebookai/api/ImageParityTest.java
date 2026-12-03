package notebookai.api;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.Random;
import java.util.zip.CRC32;
import javax.imageio.ImageIO;
import notebookai.ocr.DesktopImageIO;
import notebookai.ocr.PixelImage;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.Test;

/**
 * The API's decoder (own EXIF reader, no metadata-extractor/xmpcore) must produce exactly what the unmodified desktop adapter produces
 * (the oracle, compiled into the test source set only): same size, same bytes, for every EXIF orientation, both byte orders, PNG eXIf, the public
 * fixtures and a real EXIF-rotated photo.
 */
class ImageParityTest {
    static BufferedImage gradient(int w, int h) {
        BufferedImage img = new BufferedImage(w, h, BufferedImage.TYPE_INT_RGB);
        for (int y = 0; y < h; y++) {
            for (int x = 0; x < w; x++) {
                img.setRGB(x, y, ((x * 255 / (w - 1)) << 16) | ((y * 255 / (h - 1)) << 8) | ((x * 7 + y * 13) & 0xFF));
            }
        }
        return img;
    }

    static byte[] tiff(boolean big, int orientation, int type, int count) {
        byte hi = (byte) (orientation >> 8);
        byte lo = (byte) orientation;
        if (big) {
            return new byte[] {'M', 'M', 0, 42, 0, 0, 0, 8, 0, 1, 0x01, 0x12, 0, (byte) type, 0, 0, 0, (byte) count, hi, lo, 0, 0, 0, 0, 0, 0};
        }
        return new byte[] {'I', 'I', 42, 0, 8, 0, 0, 0, 1, 0, 0x12, 0x01, (byte) type, 0, (byte) count, 0, 0, 0, lo, hi, 0, 0, 0, 0, 0, 0};
    }

    static byte[] jpegWithExif(BufferedImage img, byte[] tiff, boolean xmpFirst) throws IOException {
        ByteArrayOutputStream o = new ByteArrayOutputStream();
        ImageIO.write(img, "jpg", o);
        byte[] jpeg = o.toByteArray();
        byte[] exif = new byte[6 + tiff.length];
        System.arraycopy(new byte[] {'E', 'x', 'i', 'f', 0, 0}, 0, exif, 0, 6);
        System.arraycopy(tiff, 0, exif, 6, tiff.length);
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.write(jpeg, 0, 2);
        if (xmpFirst) { // an APP1 segment that is not Exif (XMP) before the Exif one
            byte[] xmp = "http://ns.adobe.com/xap/1.0/\0<x/>".getBytes();
            out.write(0xFF);
            out.write(0xE1);
            out.write((xmp.length + 2) >> 8);
            out.write((xmp.length + 2) & 0xFF);
            out.write(xmp);
        }
        out.write(0xFF);
        out.write(0xE1);
        out.write((exif.length + 2) >> 8);
        out.write((exif.length + 2) & 0xFF);
        out.write(exif);
        out.write(jpeg, 2, jpeg.length - 2);
        return out.toByteArray();
    }

    static byte[] pngWithExif(BufferedImage img, byte[] tiff) throws IOException {
        ByteArrayOutputStream o = new ByteArrayOutputStream();
        ImageIO.write(img, "png", o);
        byte[] png = o.toByteArray();
        int ihdrEnd = 8 + 8 + 13 + 4; // signature + IHDR chunk
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.write(png, 0, ihdrEnd);
        out.write(new byte[] {0, 0, 0, (byte) tiff.length});
        byte[] type = {'e', 'X', 'I', 'f'};
        out.write(type);
        out.write(tiff);
        CRC32 crc = new CRC32();
        crc.update(type);
        crc.update(tiff);
        long c = crc.getValue();
        out.write(new byte[] {(byte) (c >> 24), (byte) (c >> 16), (byte) (c >> 8), (byte) c});
        out.write(png, ihdrEnd, png.length - ihdrEnd);
        return out.toByteArray();
    }

    static void assertSame(byte[] data, String what) throws Exception {
        PixelImage want = DesktopImageIO.decode(data);
        PixelImage got = ApiImageDecoder.decode(data);
        assertEquals(want.width(), got.width(), what + " width");
        assertEquals(want.height(), got.height(), what + " height");
        assertArrayEquals(want.bgr(), got.bgr(), what + " pixels");
    }

    @Test
    void everyExifOrientationInBothByteOrdersMatchesTheDesktopAdapter() throws Exception {
        BufferedImage img = gradient(37, 23);
        for (boolean big : new boolean[] {true, false}) {
            for (boolean xmpFirst : new boolean[] {false, true}) {
                for (int tag = 1; tag <= 8; tag++) {
                    assertSame(jpegWithExif(img, tiff(big, tag, 3, 1), xmpFirst), "jpeg tag " + tag + (big ? " MM" : " II") + (xmpFirst ? " xmp-first" : ""));
                }
            }
        }
        // the permutation really happens (tags 5-8 swap the axes)
        assertEquals(23, ApiImageDecoder.decode(jpegWithExif(img, tiff(true, 6, 3, 1), false)).width());
        assertEquals(37, ApiImageDecoder.decode(jpegWithExif(img, tiff(true, 1, 3, 1), false)).width());
    }

    @Test
    void outOfRangeOrOddOrientationValuesBehaveLikeTheDesktopAdapter() throws Exception {
        BufferedImage img = gradient(31, 19);
        for (int v : new int[] {0, 9, 255, 65535}) {
            assertSame(jpegWithExif(img, tiff(true, v, 3, 1), false), "value " + v);
        }
        assertSame(jpegWithExif(img, tiff(true, 6, 4, 1), false), "type LONG");   // not a SHORT
        assertSame(jpegWithExif(img, tiff(true, 6, 3, 2), false), "count 2");
    }

    @Test
    void pngExifChunkOrientationMatchesTheDesktopAdapter() throws Exception {
        BufferedImage img = gradient(29, 17);
        for (int tag = 1; tag <= 8; tag++) {
            assertSame(pngWithExif(img, tiff(false, tag, 3, 1)), "png eXIf tag " + tag);
        }
    }

    @Test
    void plainImagesAndAlphaAndGrayMatchTheDesktopAdapter() throws Exception {
        for (int type : new int[] {BufferedImage.TYPE_INT_ARGB, BufferedImage.TYPE_BYTE_GRAY, BufferedImage.TYPE_INT_RGB, BufferedImage.TYPE_3BYTE_BGR}) {
            BufferedImage img = new BufferedImage(33, 21, type);
            for (int y = 0; y < 21; y++) {
                for (int x = 0; x < 33; x++) {
                    img.setRGB(x, y, (((x * 8) & 0xFF) << 24) | (((x * 7) & 0xFF) << 16) | (((y * 12) & 0xFF) << 8) | ((x + y) & 0xFF));
                }
            }
            ByteArrayOutputStream o = new ByteArrayOutputStream();
            ImageIO.write(img, "png", o);
            assertSame(o.toByteArray(), "png type " + type);
        }
    }

    @Test
    void publicFixturesAndTheRealExifPhotoMatchTheDesktopAdapter() throws Exception {
        Path print = Paths.get("../src/test/resources/fixtures/print-900x500.png");
        Assumptions.assumeTrue(Files.isRegularFile(print), "print fixture present");
        assertSame(Files.readAllBytes(print), "print fixture");
        Path photo = Paths.get("../samples/handwriting-test.jpg");
        Assumptions.assumeTrue(Files.isRegularFile(photo), "real EXIF sample present");
        byte[] data = Files.readAllBytes(photo);
        PixelImage got = ApiImageDecoder.decode(data);
        assertEquals(1800, got.width(), "the photo's EXIF rotation is applied");
        assertEquals(4000, got.height());
        assertSame(data, "real EXIF-rotated photo");
    }

    @Test
    void corruptOrTruncatedMetadataNeverThrowsAndNeverReadsOutOfBounds() throws Exception {
        BufferedImage img = gradient(31, 19);
        byte[] base = jpegWithExif(img, tiff(true, 6, 3, 1), true);
        Random r = new Random(42);
        for (int i = 0; i < 3000; i++) {
            byte[] d = base.clone();
            int flips = 1 + r.nextInt(4);
            for (int k = 0; k < flips; k++) {
                d[r.nextInt(120)] = (byte) r.nextInt(256); // damage the header/EXIF region
            }
            int cut = r.nextInt(3) == 0 ? r.nextInt(d.length) : d.length;
            byte[] x = java.util.Arrays.copyOf(d, cut);
            int o = ExifOrientation.read(x); // must not throw
            assertTrue(o >= 0 && o <= 65535);
        }
        assertEquals(1, ExifOrientation.read(new byte[0]));
        assertEquals(1, ExifOrientation.read(new byte[] {(byte) 0xFF, (byte) 0xD8}));
        assertEquals(1, ExifOrientation.read("not an image".getBytes()));
    }
}
