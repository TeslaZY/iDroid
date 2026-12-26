// SPDX-License-Identifier: GPL-3.0-or-later
package dev.idroid.panel;

/** Gives an Android touchpad secondary press time to be classified as scrolling. */
final class TrackpadSecondary {
    static final long DELAY_MS = 72;

    interface Sink {
        void button(int device, boolean down);
    }

    private int device;
    private boolean pending, released, held;

    boolean owns(int id) {
        return (pending || held) && id == device;
    }

    boolean held(int id) {
        return held && id == device;
    }

    boolean press(int id, Sink sink) {
        if (owns(id)) return false;
        cancel(sink);
        device = id;
        pending = true;
        return true;
    }

    void release(Sink sink) {
        if (pending) released = true;
        if (held) cancel(sink);
    }

    void commit(Sink sink) {
        if (!pending) return;
        pending = false;
        sink.button(device, true);
        if (released) {
            sink.button(device, false);
            released = false;
        } else {
            held = true;
        }
    }

    void cancel(Sink sink) {
        pending = released = false;
        if (held) {
            held = false;
            sink.button(device, false);
        }
    }
}
