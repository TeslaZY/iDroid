// SPDX-License-Identifier: GPL-3.0-or-later

package dev.idroid.panel;

/** Foreground macOS media session. Called on the activity's main thread. */
final class MacMediaKeys {
    private enum State { PLAYING, PAUSING, PAUSED, RESUMING }
    private State state = State.PLAYING;

    // A guest audio burst may continue for several seconds after the player pauses.
    // Don't undo a pause on the old burst, or give up the session while Play is in flight.
    boolean keepSession(boolean guestPlaying, boolean otherPlaying) {
        if (guestPlaying) {
            if (state != State.PAUSING) state = State.PLAYING;
            return true;
        }
        if (otherPlaying || state == State.PLAYING) return false;
        if (state == State.PAUSING) state = State.PAUSED;
        return true;
    }

    int translate(int usage) {
        // macOS 27 wakes rcd on Play/Pause, but ignores the discrete Pause usage.
        // Only convert Pause once. A duplicate toggle would restart the player.
        if (usage == PanelLink.USAGE_PAUSE) {
            if (state != State.PLAYING) return 0;
            state = State.PAUSING;
            return PanelLink.USAGE_PLAY_PAUSE;
        }
        if (usage == PanelLink.USAGE_PLAY) {
            if (state == State.PLAYING) return 0;
            state = State.RESUMING;
        } else if (usage == PanelLink.USAGE_PLAY_PAUSE) {
            state = state == State.PLAYING || state == State.RESUMING ? State.PAUSING : State.RESUMING;
        }
        return usage;
    }
}
