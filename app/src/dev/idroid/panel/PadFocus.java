// SPDX-License-Identifier: GPL-3.0-or-later

package dev.idroid.panel;

import android.app.Activity;
import android.content.SharedPreferences;
import android.os.SystemClock;
import android.view.Gravity;
import android.view.InputDevice;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.Toast;

import java.io.File;
import java.io.IOException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.function.Supplier;

/**
 * Opt-in absolute touchpad capture for an Android 17+ Mac window.
 * Keep the touchscreen available for Android navigation and the release button.
 */
final class PadFocus implements FocusGate.Sink, PadMotion.Output {
    private final FocusGate gate = new FocusGate(this);
    private final PadMotion pad = new PadMotion(this);
    private final Activity activity;
    private final View panel;
    private final Button button;
    private final SharedPreferences settings;
    private final Supplier<PanelLink> current;
    private final Runnable keys;
    private boolean resumed, enabled, suspended, ignoreTouch, external, disposed;
    private int device = -1;
    private int epoch;
    private final ExecutorService gestures =
            Executors.newSingleThreadExecutor(r -> new Thread(r, "Mac three-finger swipe"));

    // Keep the preference shared with the preview builds.
    private static final String OPT = "pad_focus_preview";
    private static final int LEFT_CTRL = 29, RIGHT_CTRL = 97; // Linux input-event codes.

    PadFocus(Activity a, FrameLayout parent, View p, Supplier<PanelLink> link, Runnable refresh) {
        activity = a;
        panel = p;
        current = link;
        keys = refresh;
        settings = a.getSharedPreferences("pad_test", 0);
        enabled = settings.getBoolean(OPT, false);
        button = new Button(a);
        button.setTextSize(12);
        button.setAlpha(.84f);
        button.setFocusable(false);
        button.setOnClickListener(v -> {
            if (gate.active())
                leave();
            else
                enter();
        });
        button.setOnLongClickListener(v -> {
            enabled = false;
            suspended = false;
            settings.edit().remove(OPT).apply();
            gate.pauseCapture();
            sync();
            keys.run();
            label();
            Toast.makeText(a, R.string.mac_pad_restored, Toast.LENGTH_SHORT).show();
            return true;
        });
        float d = a.getResources().getDisplayMetrics().density;
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(
                (int) (104 * d), (int) (49 * d), Gravity.RIGHT | Gravity.CENTER_VERTICAL);
        lp.rightMargin = (int) (8 * d);
        parent.addView(button, lp);
        label();
    }

    private void label() {
        button.setText(!enabled ? R.string.mac_pad_capture
                : gate.active() ? R.string.mac_pad_release : R.string.mac_pad_resume);
    }

    private void enter() {
        enabled = true;
        suspended = false;
        settings.edit().putBoolean(OPT, true).apply();
        gate.resumeCapture();
        sync();
        keys.run();
        label();
    }

    private void leave() {
        if (!enabled) return;
        suspended = true;
        gate.pauseCapture();
        keys.run();
        label();
    }

    private void sync() {
        gate.resumed(enabled && !disposed && !external && !activity.isInPictureInPictureMode()
                && activity.hasWindowFocus() && resumed);
        gate.focused(activity.hasWindowFocus() && !external);
    }

    void update(boolean foreground, boolean otherDisplay) {
        resumed = foreground;
        external = otherDisplay;
        sync();
    }

    boolean releaseKeys() { return enabled && suspended; }
    void dispose() {
        disposed = true;
        sync();
        gestures.shutdownNow();
    }

    boolean ctrl(KeyEvent event) {
        int key = event.getKeyCode();
        if (key != KeyEvent.KEYCODE_CTRL_LEFT && key != KeyEvent.KEYCODE_CTRL_RIGHT)
            return false;
        return ctrl(key == KeyEvent.KEYCODE_CTRL_LEFT ? LEFT_CTRL : RIGHT_CTRL,
                event.getAction() == KeyEvent.ACTION_DOWN);
    }

    boolean ctrl(int code, boolean down) {
        if (!enabled || suspended || (code != LEFT_CTRL && code != RIGHT_CTRL)) return false;
        if (!gate.ctrl(code == LEFT_CTRL, down)) return false;
        suspended = true;
        // Defer until the raw key callback has returned; focus(false) drains held keys.
        panel.post(keys);
        label();
        return true;
    }

    void capture(boolean on) {
        if (!enabled && !gate.active()) return;
        gate.captured(on);
        label();
    }

    @Override public void acquire(int ticket) {
        panel.post(() -> {
            if (!gate.requesting(ticket)) return;
            if (!panel.hasWindowFocus() || !panel.isAttachedToWindow()) {
                gate.timeout(ticket);
                label();
                return;
            }
            panel.setFocusableInTouchMode(true);
            if (!panel.requestFocus()) {
                gate.timeout(ticket);
                label();
                return;
            }
            panel.requestPointerCapture(View.POINTER_CAPTURE_MODE_ABSOLUTE);
            panel.postDelayed(() -> {
                gate.timeout(ticket);
                label();
            }, 1700);
        });
    }

    @Override public void release() {
        panel.releasePointerCapture();
        label();
    }

    @Override public void reset() {
        epoch++;
        pad.cancel();
        device = -1;
        ignoreTouch = false;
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
        if (!enabled) return false;
        if (e.isFromSource(InputDevice.SOURCE_TOUCHSCREEN)) {
            if (a == MotionEvent.ACTION_DOWN && suspended && !external) {
                int[] pos = new int[2];
                button.getLocationOnScreen(pos);
                float x = e.getRawX() - pos[0], y = e.getRawY() - pos[1];
                if (x >= 0 && x < button.getWidth() && y >= 0 && y < button.getHeight()) return false;
                // Keep edge navigation usable; consume the first tap that resumes.
                float margin = 32 * activity.getResources().getDisplayMetrics().density;
                if (e.getX() > margin && e.getX() < panel.getWidth() - margin && e.getY() > margin
                        && e.getY() < panel.getHeight() - margin) {
                    enter();
                    ignoreTouch = true;
                }
            }
            boolean consumed = ignoreTouch;
            if (a == MotionEvent.ACTION_UP || a == MotionEvent.ACTION_CANCEL) ignoreTouch = false;
            return consumed;
        }
        if (!gate.active()) return false;
        if (e.isFromSource(InputDevice.SOURCE_MOUSE_RELATIVE)) {
            // Android captures a mouse at the same time. Restore its original absolute path.
            gate.pauseCapture();
            label();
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
            label();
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
