// SPDX-License-Identifier: GPL-3.0-or-later
package dev.idroid.panel;

/** Converts Android display pixels to bounded macOS point scrolls. Owned by the UI thread. */
final class TrackpadScroll {
    // The panel protocol carries the macOS HID scroll phases.
    static final int BEGAN = 1, CHANGED = 2, ENDED = 4, CANCELLED = 8;
    private static final float MAX_POINTS_PER_MS = 3.4f;
    private static final float FAST_SCROLL_POINTS_PER_MS = 0.50f;
    private static final float MIN_FLICK_VELOCITY = 2.3f;
    private static final long RELEASE_TIMEOUT_NS = 45_000_000L;
    private static final long COAST_NS = 300_000_000L;
    private static final float DEFAULT_SAMPLE_MS = 8f;
    private static final float MAX_SAMPLE_MS = 24f;
    private static final long SECONDARY_CLICK_DEBOUNCE_NS = 120_000_000L;
    private static final long GESTURE_GAP_NS = 180_000_000L;

    interface Sink {
        void send(long nanos, float dy, float dx, int phase);
    }

    private int device;
    private boolean active;
    private long lastSample = -1, downTime;
    private long coastStart, lastFrame;
    private float velocityX, velocityY;

    boolean owns(int deviceId) {
        return active && coastStart == 0 && device == deviceId;
    }

    boolean justScrolled(int deviceId, long gestureStart, long nanos) {
        return lastSample >= 0 && device == deviceId && downTime == gestureStart && nanos >= lastSample
                && nanos - lastSample <= SECONDARY_CLICK_DEBOUNCE_NS;
    }

    void move(int deviceId, long gestureStart, long nanos, float dx, float dy, float density, Sink sink) {
        if (!Float.isFinite(dx) || !Float.isFinite(dy) || (dx == 0f && dy == 0f)) return;
        if (active && (!owns(deviceId) || downTime != gestureStart || nanos - lastSample > GESTURE_GAP_NS))
            finish(nanos, true, sink);
        float ms = active ? (nanos - lastSample) / 1_000_000f : DEFAULT_SAMPLE_MS;
        if (ms <= 0) return;
        float points = 1f / Math.max(1f, density);
        double distance = Math.hypot(dx, dy);
        double speed = distance * points / ms;
        // Keep slow strokes linear. Gradually raise the gain for a deliberate flick.
        double gain = 1 + Math.min(1.8, 1.9 * Math.max(0, speed - FAST_SCROLL_POINTS_PER_MS));
        float scale = (float) Math.min(points * gain,
                MAX_POINTS_PER_MS * Math.min(ms, MAX_SAMPLE_MS) / distance);
        float x = -dx * scale, y = -dy * scale;
        if (!active || x * velocityX + y * velocityY <= 0f) {
            velocityX = x / ms;
            velocityY = y / ms;
        } else {
            // Quick lift can deliver one or two small samples. Retain part of the
            // preceding speed, but never carry it through a direction reversal.
            float weight = Math.hypot(x, y) / ms < Math.hypot(velocityX, velocityY) ? 0.25f : 0.6f;
            velocityX += weight * (x / ms - velocityX);
            velocityY += weight * (y / ms - velocityY);
        }
        sink.send(nanos, y, x, active ? CHANGED : BEGAN);
        device = deviceId;
        downTime = gestureStart;
        lastSample = nanos;
        lastFrame = 0;
        active = true;
    }

    /** Release a fast gesture with a short, bounded deceleration. */
    boolean release(long nanos, Sink sink) {
        if (!active) return false;
        double velocity = Math.hypot(velocityX, velocityY);
        if (nanos - lastSample > RELEASE_TIMEOUT_NS || velocity < FAST_SCROLL_POINTS_PER_MS) {
            finish(nanos, false, sink);
            return false;
        }
        // Give a recognized flick a useful tail even when the hardware's last
        // samples were small. The maximum coast is 3.4 × 300 / 2 = 510 points.
        float boost = (float) Math.max(1, MIN_FLICK_VELOCITY / velocity);
        velocityX *= boost;
        velocityY *= boost;
        coastStart = lastFrame = Math.max(nanos, lastSample);
        return true;
    }

    /** Emit at most one frame of tail and end at a fixed deadline, even after a delayed frame. */
    boolean coast(long nanos, Sink sink) {
        if (coastStart == 0) return false;
        long end = Math.min(nanos, coastStart + COAST_NS);
        if (end <= lastFrame) return true;
        float midpoint = ((end - coastStart) + (lastFrame - coastStart)) / (2f * COAST_NS);
        float interval = Math.min(MAX_SAMPLE_MS, (end - lastFrame) / 1_000_000f);
        float weight = (1f - midpoint) * interval;
        sink.send(end, velocityY * weight, velocityX * weight, CHANGED);
        lastFrame = end;
        if (end - coastStart < COAST_NS) return true;
        finish(end, false, sink);
        return false;
    }

    void finish(long nanos, boolean cancelled, Sink sink) {
        if (!active) return;
        active = false;
        coastStart = 0;
        sink.send(Math.max(nanos, Math.max(lastSample, lastFrame)), 0f, 0f, cancelled ? CANCELLED : ENDED);
    }
}
