package notebookai.api;

/**
 * Reads ONLY the EXIF Orientation tag (0x0112) from a JPEG (APP1 "Exif" segment) or PNG (eXIf chunk). This replaces metadata-extractor (and its
 * xmpcore dependency) in the API runtime. Every read is bounds-checked; anything unexpected yields 1 ("normal"), exactly like the desktop adapter,
 * which also falls back to 1 when the metadata cannot be read. Parity with the desktop adapter is enforced by tests.
 */
final class ExifOrientation {
    private ExifOrientation() {}

    static int read(byte[] d) {
        try {
            int v = -1;
            if (d.length > 3 && u8(d, 0) == 0xFF && u8(d, 1) == 0xD8) {
                v = fromJpeg(d);
            } else if (d.length > 8 && u8(d, 0) == 0x89 && d[1] == 'P' && d[2] == 'N' && d[3] == 'G') {
                v = fromPng(d);
            }
            return v < 0 ? 1 : v;
        } catch (RuntimeException e) { // defensive: never fail a request because of metadata
            return 1;
        }
    }

    private static int fromJpeg(byte[] d) {
        int i = 2;
        while (i + 4 <= d.length) {
            if (u8(d, i) != 0xFF) {
                i++;
                continue;
            }
            int m = u8(d, i + 1);
            if (m == 0xFF) { // fill byte
                i++;
                continue;
            }
            if (m == 0xD8 || m == 0x01 || (m >= 0xD0 && m <= 0xD7)) { // markers without a length
                i += 2;
                continue;
            }
            if (m == 0xD9 || m == 0xDA) { // EOI / start of scan: no metadata beyond this point
                break;
            }
            int len = (u8(d, i + 2) << 8) | u8(d, i + 3);
            int start = i + 4;
            int end = i + 2 + len;
            if (len < 2 || end > d.length) {
                break;
            }
            if (m == 0xE1 && end - start >= 6 && d[start] == 'E' && d[start + 1] == 'x' && d[start + 2] == 'i' && d[start + 3] == 'f' && d[start + 4] == 0 && d[start + 5] == 0) {
                int o = fromTiff(d, start + 6, end);
                if (o >= 0) {
                    return o;
                }
            }
            i = end;
        }
        return -1;
    }

    private static int fromPng(byte[] d) {
        int i = 8;
        while (i + 12 <= d.length) {
            long len = u32(d, i, true);
            int dataStart = i + 8;
            long dataEnd = dataStart + len;
            if (len < 0 || dataEnd + 4 > d.length) {
                break;
            }
            if (d[i + 4] == 'e' && d[i + 5] == 'X' && d[i + 6] == 'I' && d[i + 7] == 'f') {
                return fromTiff(d, dataStart, (int) dataEnd);
            }
            if (d[i + 4] == 'I' && d[i + 5] == 'E' && d[i + 6] == 'N' && d[i + 7] == 'D') {
                break;
            }
            i = (int) (dataEnd + 4);
        }
        return -1;
    }

    /** TIFF structure starting at {@code base}: reads IFD0 and returns the Orientation value, or -1 when absent/unreadable. */
    private static int fromTiff(byte[] d, int base, int end) {
        if (end - base < 8) {
            return -1;
        }
        boolean big;
        if (d[base] == 'M' && d[base + 1] == 'M') {
            big = true;
        } else if (d[base] == 'I' && d[base + 1] == 'I') {
            big = false;
        } else {
            return -1;
        }
        if (u16(d, base + 2, big) != 42) {
            return -1;
        }
        long ifd = u32(d, base + 4, big);
        long pos = base + ifd;
        if (ifd < 8 || pos + 2 > end) {
            return -1;
        }
        int count = u16(d, (int) pos, big);
        for (int k = 0; k < count && k < 1000; k++) {
            long e = pos + 2 + 12L * k;
            if (e + 12 > end) {
                return -1;
            }
            if (u16(d, (int) e, big) == 0x0112) {
                if (u16(d, (int) e + 2, big) == 3 && u32(d, (int) e + 4, big) == 1) { // SHORT, count 1
                    return u16(d, (int) e + 8, big);
                }
                return -1;
            }
        }
        return -1;
    }

    private static int u8(byte[] d, int i) {
        return d[i] & 0xFF;
    }

    private static int u16(byte[] d, int i, boolean big) {
        return big ? (u8(d, i) << 8) | u8(d, i + 1) : (u8(d, i + 1) << 8) | u8(d, i);
    }

    private static long u32(byte[] d, int i, boolean big) {
        long a = u16(d, i, big);
        long b = u16(d, i + 2, big);
        return big ? (a << 16) | b : (b << 16) | a;
    }
}
