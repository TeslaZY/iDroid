// SPDX-License-Identifier: GPL-3.0-or-later

package dev.idroid.panel;

public final class PadMotionTest implements PadMotion.Output {
    private final PadMotion pad = new PadMotion(this);
    private int state, requests, shortcuts, modifier, key, taps, buttons, lastPress, scrolls;
    private float x, y;

    @Override public void horizontal(boolean fingerRight) {
        requests++;
        PadMotion.route(this, fingerRight, state);
    }

    @Override public void shortcut(int mod, int usage) {
        shortcuts++;
        modifier = mod;
        key = usage;
    }

    @Override public void pointer(float dx, float dy, int mask) {
        if (mask != 0) {
            taps++;
            lastPress = mask;
        }
        buttons = mask;
    }

    @Override public void scroll(float dx, float dy) {
        scrolls++;
        x += dx;
        y += dy;
    }

    private static void check(boolean ok, String message) {
        if (!ok) throw new AssertionError(message);
    }

    private void swipe(float dx, float dy, int mod, int usage) {
        int before = shortcuts;
        int queries = requests;
        pad.start(0);
        pad.sample(1, 0, 0, 0);
        pad.sample(2, 0, 0, 15);
        pad.sample(3, 0, 0, 0);
        pad.sample(3, dx / 2, dy / 2, 0);
        check(shortcuts == before, "short motion must not navigate");
        pad.sample(3, dx, dy, 0);
        pad.sample(3, dx * 2, dy * 2, 0);
        pad.lift(false, 90);
        pad.sample(2, 24, 55, 20);
        pad.lift(true, 100);
        check(shortcuts == before + 1 && modifier == mod && key == usage, "one chord in the expected direction");
        check(requests == queries + (dx == 0 ? 0 : 1), "only horizontal swipes query the guest");
        check(taps == 0 && scrolls == 0, "lifting fingers must not tap or scroll");
    }

    private void threeFingers() {
        for (int front : new int[] {'B', 'N', '?', -1, 'B'}) {
            state = front;
            boolean browser = front == 'B';
            swipe(-10, 0, browser ? 0xe3 : 0xe0, browser ? 0x2f : 0x4f);
            swipe(10, 0, browser ? 0xe3 : 0xe0, browser ? 0x30 : 0x50);
            swipe(0, -10, 0xe0, 0x52);
            swipe(0, 10, 0xe0, 0x51);
        }
    }

    private void twoFingers() {
        state = 'B';
        pad.start(0);
        pad.sample(2, 0, 0, 12);
        pad.lift(false, 90);
        pad.sample(1, 0, 3, 0);
        check(buttons == 0, "tap waits for both fingers to lift");
        pad.lift(true, 100);
        check(taps == 1 && lastPress == 2 && buttons == 0, "one secondary click and release");
        pad.start(0);
        pad.sample(2, 0, 0, 15);
        pad.sample(2, 0, 3, 15);
        pad.sample(2, 16, 3, 15);
        pad.lift(true, 120);
        check(scrolls == 2 && x == 16 && y == 3, "both scroll axes");
        pad.start(0);
        pad.sample(2, 18, 0, 15);
        pad.sample(2, 16, 0, 15);
        pad.sample(2, 2, 0, 15);
        pad.lift(true, 120);
        check(scrolls == 4 && x == 0 && y == 3, "horizontal scroll in browser");
        check(requests == 0 && shortcuts == 0 && taps == 1, "scroll must not tap or navigate");

        pad.start(0);
        pad.sample(2, 0, 0, 15);
        pad.sample(2, 0, 0, 23);
        check(shortcuts == 1 && key == 0x2e && modifier == 0xe3, "zoom in");
        pad.sample(2, 0, 0, 15);
        pad.lift(true, 120);
        check(shortcuts == 2 && key == 0x2d && modifier == 0xe3, "zoom out");
        check(scrolls == 4 && taps == 1, "pinch must not tap or scroll");
    }

    private void cancellation() {
        pad.start(0);
        pad.sample(4, 0, 0, 0);
        pad.sample(4, 0, 15, 0);
        pad.lift(true, 140);
        check(requests == 0 && shortcuts == 0 && taps == 0, "ignore unsupported gestures");
        pad.start(0);
        pad.sample(1, 0, 0, 0);
        pad.button(1);
        pad.cancel();
        pad.lift(true, 50);
        check(taps == 1 && lastPress == 1 && buttons == 0, "cancel releases a held button without a tap");
    }

    public static void main(String[] args) {
        new PadMotionTest().threeFingers();
        new PadMotionTest().twoFingers();
        new PadMotionTest().cancellation();
    }
}
