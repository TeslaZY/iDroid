// SPDX-License-Identifier: GPL-3.0-or-later

package dev.idroid.panel;

/** One foreground input stream. Positive targets are Android communication port IDs. */
final class MacMicPolicy {
    enum Mode { SYSTEM, AUTO, HEADSET }
    static final int SYSTEM = 0, BUILTIN = -1, SILENT = -2;
    private final Mode mode;
    private int failedPort;

    // Guarded by MicLink.gate. Only a stream already delivering PCM may survive
    // a temporary overlay. Multiple lifecycle callbacks must not extend the limit.
    static final class Window {
        static final long IDLE_MS = 200;
        private long lastWrite = -1, until;

        void focus(boolean active) {
            until = active ? Long.MAX_VALUE : 0;
            if (!active) idle();
        }

        void wrote(long now) { lastWrite = now; }

        boolean obscure(long now) {
            if (until == Long.MAX_VALUE && lastWrite >= 0 && now - lastWrite <= IDLE_MS)
                until = now + 12_000;
            return until != Long.MAX_VALUE && now < until;
        }

        boolean allowed(long now) { return now < until; }

        void idle() {
            lastWrite = -1;
            if (until != Long.MAX_VALUE) until = 0;
        }
    }

    MacMicPolicy(Mode mode) {
        this.mode = mode;
    }

    static Mode load(String saved, boolean legacyHeadsetOnly) {
        for (Mode mode : Mode.values()) if (mode.name().equals(saved)) return mode;
        return legacyHeadsetOnly ? Mode.HEADSET : Mode.SYSTEM;
    }

    int target(int headsetPort) {
        if (mode == Mode.SYSTEM) return SYSTEM;
        if (headsetPort != failedPort) failedPort = 0;
        if (headsetPort > 0 && headsetPort != failedPort) return headsetPort;
        return mode == Mode.AUTO ? BUILTIN : SILENT;
    }

    // Don't keep interrupting live built-in audio for a headset that rejects SCO.
    // A reconnect or a new guest recording gets a fresh attempt.
    void failed(int port) {
        failedPort = port;
    }

    void idle() {
        failedPort = 0;
    }
}
