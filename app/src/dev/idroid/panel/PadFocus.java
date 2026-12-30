// SPDX-License-Identifier: GPL-3.0-or-later

package dev.idroid.panel;

import android.app.Activity;
import android.os.SystemClock;
import android.view.InputDevice;
import android.view.MotionEvent;
import android.view.View;

import java.io.File;
import java.io.IOException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.function.Supplier;

/**
 * Automatic absolute touchpad capture for an Android 17+ Mac window.
 * Keep the touchscreen available for Android navigation.
 */
final class PadFocus implements FocusGate.Sink, PadMotion.Output {
    private final FocusGate gate = new FocusGate(this);
    private final PadMotion pad = new PadMotion(this);
    private final Activity activity;
    private final View panel;
    private final Supplier<PanelLink> current;
    private final boolean enabled;
    private boolean foreground, external, disposed;
    private int device = -1;
    private int epoch;
    private final ExecutorService gestures =
            Executors.newSingleThreadExecutor(r -> new Thread(r, "Mac three-finger swipe"));

    // Keep the preference shared with the preview builds.
    private static final String OPT = "pad_focus_preview";

    PadFocus(Activity a, View p, Supplier<PanelLink> link) {
        activity = a;
        panel = p;
        current = link;
        enabled = "M367FC".equalsIgnoreCase(android.os.Build.MODEL)
                || a.getSharedPreferences("pad_test", 0).getBoolean(OPT, false);
    }

    void update(boolean resumed, boolean otherDisplay) {
        external = otherDisplay;
        boolean focused = enabled && !disposed && !external && !activity.isInPictureInPictureMode()
                && activity.hasWindowFocus() && resumed;
        if (foreground == focused) return;
        foreground = focused;
        gate.focused(focused);
        if (focused) gate.resumeCapture();
        gate.resumed(focused);
    }

    void dispose() {
        disposed = true;
        update(false, external);
        gestures.shutdownNow();
    }

    void capture(boolean on) {
        if (enabled) gate.captured(on);
    }

    @Override public void acquire(int ticket) {
        panel.post(() -> {
            if (!gate.requesting(ticket)) return;
            if (!panel.hasWindowFocus() || !panel.isAttachedToWindow()) {
                gate.timeout(ticket);
                return;
            }
            panel.setFocusableInTouchMode(true);
            if (!panel.requestFocus()) {
                gate.timeout(ticket);
                return;
            }
            panel.requestPointerCapture(View.POINTER_CAPTURE_MODE_ABSOLUTE);
            panel.postDelayed(() -> gate.timeout(ticket), 1700);
        });
    }

    @Override public void release() {
        panel.releasePointerCapture();
    }

    @Override public void reset() {
        epoch++;
        pad.cancel();
        device = -1;
    }

    @Override public void pointer(float dx, float dy, int buttons) {
        PanelLink l = current.get();
        if (l != null) l.pointer(System.nanoTime(), buttons, 0, dx, dy);
    }

    @Override public void scroll(float dx, float dy) {
        PanelLink l = current.get();
        if (l != null) l.wheel(-dy * .38f, -dx * .38f);
    }

    @Override public void horizontal(boolean fingerRight) {
        if (disposed || !gate.active()) return;
        int session = epoch;
        long started = SystemClock.uptimeMillis();
        File home = Device.MAC.home(activity);
        gestures.execute(() -> {
            int result = -1;
            try (HostSocket socket = MacInputSource.connect(home)) {
                socket.setSoTimeout(180);
                socket.getOutputStream().write('B');
                result = socket.getInputStream().read();
            } catch (IOException ignored) {
                // Old or restarting session. Retain the original shortcut.
            }
            final int state = result;
            panel.post(() -> {
                if (disposed || session != epoch || !gate.active() || !panel.hasWindowFocus()
                        || SystemClock.uptimeMillis() - started > 350)
                    return;
                PadMotion.route(this, fingerRight, state);
            });
        });
    }

    @Override public void shortcut(int mod, int key) {
        PanelLink l = current.get();
        if (l != null) l.tapKeyboardShortcut(mod, key);
    }

    private static float resolution(InputDevice d, int axis) {
        InputDevice.MotionRange r = d.getMotionRange(axis, InputDevice.SOURCE_TOUCHPAD);
        return r == null ? 0 : r.getResolution();
    }

    boolean event(MotionEvent e) {
        int a = e.getActionMasked();
        if (!enabled || e.isFromSource(InputDevice.SOURCE_TOUCHSCREEN)) return false;
        if (!gate.active()) return false;
        if (e.isFromSource(InputDevice.SOURCE_MOUSE_RELATIVE)) {
            // Android captures a mouse at the same time. Restore its original absolute path.
            gate.pauseCapture();
                return true;
        }
        if (!e.isFromSource(InputDevice.SOURCE_TOUCHPAD)) return false;
        if (a == MotionEvent.ACTION_CANCEL) {
            reset();
            return true;
        }
        InputDevice d = e.getDevice();
        if (d == null) return true;
        if (device != -1 && device != e.getDeviceId()) return true;
        float rx = resolution(d, MotionEvent.AXIS_X), ry = resolution(d, MotionEvent.AXIS_Y);
        if (!(rx > 0 && ry > 0)) {
            gate.pauseCapture();
                return true;
        }
        int n = e.getPointerCount();
        if (a == MotionEvent.ACTION_DOWN) {
            device = e.getDeviceId();
            pad.start(e.getEventTime());
        }
        if (a == MotionEvent.ACTION_BUTTON_PRESS || a == MotionEvent.ACTION_BUTTON_RELEASE) {
            pad.button((e.getButtonState() & 3) == 1 && n == 2 ? 2 : e.getButtonState() & 3);
            return true;
        }
        if (device == -1) return true;
        if (a == MotionEvent.ACTION_UP || a == MotionEvent.ACTION_POINTER_UP) {
            boolean last = a == MotionEvent.ACTION_UP;
            pad.lift(last, e.getEventTime());
            if (last) device = -1;
        } else if (a == MotionEvent.ACTION_DOWN || a == MotionEvent.ACTION_POINTER_DOWN
                || a == MotionEvent.ACTION_MOVE) {
            float x = 0, y = 0;
            for (int i = 0; i < n; i++) {
                x += e.getX(i) / rx;
                y += e.getY(i) / ry;
            }
            float distance =
                    n == 2 ? (float) Math.hypot((e.getX(0) - e.getX(1)) / rx, (e.getY(0) - e.getY(1)) / ry) : 0;
            pad.sample(n, x / n, y / n, distance);
        }
        return true;
    }
}
