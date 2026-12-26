// SPDX-License-Identifier: GPL-3.0-or-later
package dev.idroid.panel;

/** Converts Android display pixels to bounded macOS point scrolls. Owned by the UI thread. */
final class TrackpadScroll {
    // The panel protocol carries the macOS HID scroll phases.
    static final int BEGAN = 1, CHANGED = 2, ENDED = 4, CANCELLED = 8;
    private static final float MAX_POINTS_PER_MS = 1.8f;
    private static final float DEFAULT_SAMPLE_MS = 8f;
    private static final float MAX_SAMPLE_MS = 24f;
    private static final long GESTURE_GAP_NS = 180_000_000L;

    interface Sink {
        void send(long nanos, float dy, float dx, int phase);
    }

    private int device;
    private boolean active;
    private long lastSample;

    boolean owns(int deviceId) {
        return active && device == deviceId;
    }

    void move(int deviceId, long nanos, float dx, float dy, float density, Sink sink) {
        if (!Float.isFinite(dx) || !Float.isFinite(dy) || (dx == 0f && dy == 0f)) return;
        if (active && (!owns(deviceId) || nanos - lastSample > GESTURE_GAP_NS)) finish(nanos, true, sink);
        float ms = active ? (nanos - lastSample) / 1_000_000f : DEFAULT_SAMPLE_MS;
        if (ms <= 0) return;
        float points = 1f / Math.max(1f, density);
        double distance = Math.hypot(dx, dy);
        // Bound the vector, not each axis. Discard excess rather than replaying it after lift.
        float scale = (float) Math.min(points, MAX_POINTS_PER_MS * Math.min(ms, MAX_SAMPLE_MS) / distance);
        sink.send(nanos, -dy * scale, -dx * scale, active ? CHANGED : BEGAN);
        device = deviceId;
        lastSample = nanos;
        active = true;
    }

    void finish(long nanos, boolean cancelled, Sink sink) {
        if (!active) return;
        active = false;
        sink.send(Math.max(nanos, lastSample), 0f, 0f, cancelled ? CANCELLED : ENDED);
    }
}
