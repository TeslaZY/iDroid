// SPDX-License-Identifier: GPL-3.0-or-later
package dev.idroid.panel;

/** Main-thread state. A connected FIFO alone never proves a keyboard was grabbed. */
final class KeyboardLease {
    private int acknowledged, held, failures;

    void resetSession() {
        acknowledged = held = failures = 0;
    }

    void disconnected() {
        acknowledged = held = 0;
    }

    boolean acknowledge(int requested, int reply) {
        if (requested <= 0 || requested != reply) return false;
        acknowledged = reply;
        held = failures = 0;
        return true;
    }

    int count(int requested) {
        return requested > 0 && requested == acknowledged ? held : 0;
    }

    void report(int requested, int count) {
        if (requested > 0 && requested == acknowledged) held = Math.max(0, count);
    }

    int retryDelay() {
        if (failures >= 4) return -1;
        return 300 << failures++;
    }
}
