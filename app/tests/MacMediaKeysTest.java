// SPDX-License-Identifier: GPL-3.0-or-later

package dev.idroid.panel;

/** Run with the app's compiled classes on the classpath for the HID constants. */
public final class MacMediaKeysTest {
    private static void check(boolean ok, String message) {
        if (!ok) throw new AssertionError(message);
    }

    public static void main(String[] args) {
        MacMediaKeys keys = new MacMediaKeys();
        check(!keys.keepSession(false, false), "an idle guest cannot claim the headset");
        check(keys.keepSession(true, false), "guest playback");
        check(keys.translate(0xb0) == 0, "already playing");
        check(keys.translate(0xb1) == 0xcd, "pause must wake rcd");
        check(keys.keepSession(true, false), "old audio tail");
        check(keys.translate(0xb1) == 0, "duplicate pause while draining");
        for (int i = 0; i < 75; i++) check(keys.keepSession(false, false), "long pause");
        check(keys.translate(0xb1) == 0, "duplicate pause while stopped");
        check(keys.translate(0xb0) == 0xb0, "explicit resume");
        check(keys.keepSession(false, false), "waiting for resumed audio");
        check(keys.keepSession(true, false), "audio resumed");
        check(keys.translate(0xb5) == 0xb5, "next track");
        check(!keys.keepSession(false, false), "natural end");

        keys = new MacMediaKeys();
        check(keys.translate(0xcd) == 0xcd, "toggle pause");
        check(keys.keepSession(false, false), "paused by toggle");
        check(keys.translate(0xcd) == 0xcd, "toggle play");
        check(keys.keepSession(false, false), "waiting after toggle");
        check(keys.keepSession(true, false), "playing after toggle");
        check(keys.translate(0xb1) == 0xcd, "second pause");
        check(!keys.keepSession(false, true), "yield to Android player");
    }
}
