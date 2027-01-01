// SPDX-License-Identifier: GPL-3.0-or-later

package dev.idroid.panel;

// Distances are millimetres. A gesture cannot turn into a tap as fingers come off.
final class PadMotion {
    interface Output {
        void pointer(float dx, float dy, int buttons);
        void scroll(float dx, float dy);
        void shortcut(int modifier, int key);
        void horizontal(boolean fingerRight);
    }

    static final int CTRL = 0xe0, CMD = 0xe3, RIGHT = 0x4f, LEFT = 0x50, DOWN = 0x51, UP = 0x52;
    private static final int LEFT_BRACKET = 0x2f, RIGHT_BRACKET = 0x30, EQUALS = 0x2e, MINUS = 0x2d;
    private static final int WAIT = 0, SCROLL = 1, PINCH = 2;
    private final Output out;
    private float x0, y0, x, y, span, scale, far;
    private int peak, mode, buttons;
    private boolean moved, lifting, pressed, sent;
    private long since;

    PadMotion(Output out) { this.out = out; }

    // Safari and other browsers use Command-[ and Command-]. For other
    // windows (or an unavailable agent) keep the direction used for Spaces.
    static void route(Output out, boolean fingerRight, int state) {
        if (state == 'B')
            out.shortcut(CMD, fingerRight ? RIGHT_BRACKET : LEFT_BRACKET);
        else
            out.shortcut(CTRL, fingerRight ? LEFT : RIGHT);
    }

    void cancel() {
        if (buttons != 0) out.pointer(0, 0, 0);
        peak = buttons = mode = 0;
        moved = lifting = pressed = sent = false;
        far = 0;
    }

    void button(int mask) {
        if (mask == buttons) return;
        if (mask != 0) pressed = true;
        buttons = mask;
        out.pointer(0, 0, buttons);
    }

    void start(long time) {
        if (peak != 0) cancel();
        since = time;
        moved = lifting = sent = false;
        pressed = buttons != 0;
        mode = WAIT;
        far = 0;
    }

    void lift(boolean last, long time) {
        lifting = true;
        if (!last) return;
        if (!pressed && !moved && (peak == 1 || peak == 2) && time >= since && time - since <= 240) {
            out.pointer(0, 0, peak == 1 ? 1 : 2);
            out.pointer(0, 0, 0);
        }
        cancel();
    }

    void sample(int n, float cx, float cy, float distance) {
        if (lifting || n < peak || n < 1) return;
        if (n > peak) {
            peak = n;
            x0 = x = cx;
            y0 = y = cy;
            span = scale = distance;
            far = 0;
            if (n >= 3) moved = true;
            return;
        }
        float sx = cx - x0, sy = cy - y0, dx = cx - x, dy = cy - y;
        x = cx;
        y = cy;
        far = Math.max(far, (float) Math.hypot(sx, sy));
        if (far > 1.4f) moved = true;
        // Ignore four or more fingers. Never guess a missing fourth contact.
        if (n > 3 || sent) return;
        if (n == 3) {
            if (pressed || mode != WAIT) return;
            if (Math.max(Math.abs(sx), Math.abs(sy)) >= 8f) {
                if (Math.abs(sx) > 1.25f * Math.abs(sy)) {
                    sent = true;
                    out.horizontal(sx > 0);
                } else if (Math.abs(sy) > 1.25f * Math.abs(sx)) {
                    sent = true;
                    out.shortcut(CTRL, sy < 0 ? UP : DOWN);
                }
            }
            return;
        }
        if (n == 1) {
            if (far > .25f || buttons != 0) out.pointer(dx * 15f, dy * 15f, buttons);
            return;
        }
        if (pressed) return;
        float stretch = Math.abs(distance - span);
        if (stretch > 2f) moved = true;
        if (mode == WAIT) {
            if (stretch >= 3f && stretch > 1.6f * far && span > 3f)
                mode = PINCH;
            else if (far > 1.4f && far > stretch * .8f) {
                // Horizontal travel belongs to the scroll view too. Only the guest
                // knows whether it has scrollable content or history navigation.
                mode = SCROLL;
                dx = sx;
                dy = sy;
            }
            if (mode != WAIT) moved = true;
        }
        if (mode == PINCH && Math.abs(distance - scale) >= 6f && distance > 1f) {
            out.shortcut(CMD, distance > scale ? EQUALS : MINUS);
            scale = distance;
        } else if (mode == SCROLL && (dx != 0 || dy != 0))
            out.scroll(dx, dy);
    }
}
