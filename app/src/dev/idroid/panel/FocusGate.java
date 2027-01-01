// SPDX-License-Identifier: GPL-3.0-or-later

package dev.idroid.panel;

// A manual escape lasts until an explicit click. Loss of focus is temporary.
final class FocusGate {
    private boolean resumed, focused, manual, pending, active;
    private boolean left, right;
    private int generation;

    interface Sink {
        void acquire(int generation);
        void release();
        void reset();
    }

    private final Sink sink;

    FocusGate(Sink sink) { this.sink = sink; }
    boolean wanted() { return resumed && focused && !manual; }
    boolean active() { return active && wanted(); }
    boolean manual() { return manual; }
    boolean requesting(int token) { return pending && wanted() && token == generation; }
    void resumed(boolean on) {
        resumed = on;
        reconcile();
    }

    void focused(boolean on) {
        focused = on;
        reconcile();
    }

    void pauseCapture() {
        manual = true;
        reconcile();
    }

    void resumeCapture() {
        manual = false;
        reconcile();
    }

    void timeout(int token) {
        if (requesting(token)) pauseCapture();
    }

    boolean ctrl(boolean isLeft, boolean down) {
        if (isLeft)
            left = down;
        else
            right = down;
        if (left && right && wanted()) {
            pauseCapture();
            return true;
        }
        return false;
    }

    void captured(boolean on) {
        if (on) {
            if (!wanted() || (!pending && !active)) {
                sink.release();
                return;
            }
            active = true;
            pending = false;
        } else if (active) {
            active = false;
            sink.reset();
            // Never fight an OS revocation. A later focus gain or a tap can retry.
        }
    }

    private void reconcile() {
        if (wanted()) {
            if (!pending && !active) {
                pending = true;
                sink.acquire(++generation);
            }
        } else {
            left = right = false;
            if (pending || active) {
                pending = active = false;
                ++generation;
                sink.reset();
                sink.release();
            }
        }
    }
}
