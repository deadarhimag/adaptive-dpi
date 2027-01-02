package org.adaptivedpi.android;

import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;

final class AppearanceDisplayPixels {
    static final int GRID = 10;
    static final int CELL = 4;
    static final int SIDE = GRID * CELL;
    static final int BLACK = 0xff000000;
    static final int WHITE = 0xffffffff;

    enum Visibility { VISIBLE, HIDDEN, UNKNOWN }
    enum Agreement { AGREES, DIFFERS, UNKNOWN }

    record Area(int left, int top, int width, int height) {
        boolean fits(int displayWidth, int displayHeight) {
            return left >= 0 && top >= 0 && width > 0 && height > 0
                    && (long) left + width <= displayWidth && (long) top + height <= displayHeight;
        }

        boolean intersects(Area other) {
            return left < (long) other.left + other.width && other.left < (long) left + width
                    && top < (long) other.top + other.height && other.top < (long) top + height;
        }
    }

    interface Rows {
        void read(int[] destination, int left, int top, int width);
    }

    // Both pins come from independent, already qualified visible and hidden controls.
    record References(Area area, String visibleRgbSha256, String hiddenRgbSha256) {
        boolean valid(int width, int height, Area marker) {
            return area != null && area.fits(width, height) && !area.intersects(marker)
                    && (long) area.width * area.height <= 1_048_576
                    && validHash(visibleRgbSha256) && validHash(hiddenRgbSha256)
                    && !visibleRgbSha256.equals(hiddenRgbSha256);
        }

        private static boolean validHash(String value) {
            return value != null && value.matches("[0-9a-f]{64}");
        }
    }

    private AppearanceDisplayPixels() {}

    static int cell(long token, int x, int y) {
        if (x == 0 || y == 0 || x == GRID - 1 || y == GRID - 1) {
            return ((x + y) & 1) == 0 ? BLACK : WHITE;
        }
        int bit = (y - 1) * 8 + x - 1;
        return ((token >>> bit) & 1) == 0 ? BLACK : WHITE;
    }

    static boolean hasMarker(Rows frame, Area marker, long token) {
        int[] row = new int[SIDE];
        for (int y = 0; y < SIDE; y++) {
            frame.read(row, marker.left, marker.top + y, SIDE);
            for (int x = 0; x < SIDE; x++) {
                if (row[x] != cell(token, x / CELL, y / CELL)) return false;
            }
        }
        return true;
    }

    static Visibility classify(Rows frame, References references) {
        if (references == null) return Visibility.UNKNOWN;
        String actual = rgbDigest(frame, references.area);
        if (actual == null) return Visibility.UNKNOWN;
        if (actual.equals(references.visibleRgbSha256)) return Visibility.VISIBLE;
        if (actual.equals(references.hiddenRgbSha256)) return Visibility.HIDDEN;
        return Visibility.UNKNOWN;
    }

    static String rgbDigest(Rows frame, Area area) {
        MessageDigest digest = newDigest();
        int[] row = new int[area.width];
        byte[] rgb = new byte[area.width * 3];
        for (int y = 0; y < area.height; y++) {
            frame.read(row, area.left, area.top + y, area.width);
            int offset = 0;
            for (int pixel : row) {
                if ((pixel >>> 24) != 0xff) return null;
                rgb[offset++] = (byte) (pixel >>> 16);
                rgb[offset++] = (byte) (pixel >>> 8);
                rgb[offset++] = (byte) pixel;
            }
            digest.update(rgb);
        }
        char[] result = new char[64];
        String alphabet = "0123456789abcdef";
        int index = 0;
        for (byte value : digest.digest()) {
            result[index++] = alphabet.charAt((value & 0xff) >>> 4);
            result[index++] = alphabet.charAt(value & 0x0f);
        }
        return new String(result);
    }

    private static MessageDigest newDigest() {
        try {
            return MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException missing) {
            throw new IllegalStateException(missing);
        }
    }

    static Agreement compare(boolean rawVisible, Visibility pixels) {
        if (pixels == Visibility.UNKNOWN) return Agreement.UNKNOWN;
        return rawVisible == (pixels == Visibility.VISIBLE) ? Agreement.AGREES : Agreement.DIFFERS;
    }
}
