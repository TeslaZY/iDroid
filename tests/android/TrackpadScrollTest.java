// SPDX-License-Identifier: GPL-3.0-or-later
package dev.idroid.panel;

import java.util.ArrayList;
import java.util.List;

public final class TrackpadScrollTest {
    private static void check(boolean ok, String message) {
        if (!ok) throw new AssertionError(message);
    }

    public static void main(String[] args) {
        TrackpadScroll scroll = new TrackpadScroll();
        List<Integer> phases = new ArrayList<>();
        List<Float> xs = new ArrayList<>(), ys = new ArrayList<>();
        TrackpadScroll.Sink sink = (time, dy, dx, phase) -> {
            phases.add(phase);
            xs.add(dx);
            ys.add(dy);
        };
        long start = 1_000_000_000L;
        scroll.move(10, 10L, start, 0f, Float.NaN, 2f, sink);
        scroll.move(10, 10L, start, 0f, 0f, 2f, sink);
        check(phases.isEmpty(), "invalid or empty deltas must not start a gesture");
        scroll.move(10, 10L, start, 0.5f, -2f, 2f, sink);
        check(scroll.owns(10) && phases.get(0) == TrackpadScroll.BEGAN, "physical gesture starts once");
        check(xs.get(0) == -0.25f && ys.get(0) == 1f, "fractional points and direction");
        scroll.move(10, 10L, start + 8_000_000L, -3f, 4f, 2f, sink);
        check(phases.get(1) == TrackpadScroll.CHANGED && ys.get(1) == -2f, "reversal has no queued tail");
        scroll.move(10, 10L, start + 16_000_000L, 300f, -400f, 2f, sink);
        check(Math.hypot(xs.get(2), ys.get(2)) < 27.21, "bounded travel at the actual sample rate");
        check(Math.abs(xs.get(2) / ys.get(2) + 0.75f) < 0.001f, "diagonal angle preserved");
        scroll.move(10, 10L, start + 16_000_000L, 100f, 100f, 2f, sink);
        check(phases.size() == 3, "same timestamp must not buy a second speed budget");
        check(scroll.justScrolled(10, 10L, start + 80_000_000L), "same trackpad is debounced briefly after scroll");
        check(!scroll.justScrolled(10, 11L, start + 80_000_000L),
                "a new two-finger tap is allowed while the previous swipe is coasting");
        check(!scroll.justScrolled(2, 10L, start + 80_000_000L), "an independent mouse is never debounced");
        check(!scroll.justScrolled(10, 10L, start + 140_000_000L), "intentional secondary click after a pause");
        scroll.finish(start + 24_000_000L, false, sink);
        scroll.finish(start + 24_000_000L, false, sink);
        check(phases.size() == 4 && phases.get(3) == TrackpadScroll.ENDED && xs.get(3) == 0f
                && ys.get(3) == 0f, "lift ends the scroll without injecting more distance");
        scroll.move(12, 10L, start + 32_000_000L, 0f, -2f, 1f, sink);
        scroll.move(10, 10L, start + 40_000_000L, 0f, -2f, 1f, sink);
        check(phases.get(5) == TrackpadScroll.CANCELLED && phases.get(6) == TrackpadScroll.BEGAN
                && scroll.owns(10) && !scroll.owns(12), "device change ends the old gesture");

        scroll.finish(start + 50_000_000L, true, sink);
        TrackpadScroll slow = new TrackpadScroll();
        slow.move(1, 10L, start, 0f, -2f, 2f, sink);
        check(!slow.release(start + 8_000_000L, sink), "slow motion stops on lift");
        TrackpadScroll flick = new TrackpadScroll();
        flick.move(1, 10L, start, 0f, -8f, 2f, sink);
        flick.move(1, 10L, start + 8_000_000L, 0f, -24f, 2f, sink);
        int firstTail = phases.size();
        check(flick.release(start + 12_000_000L, sink), "fast release continues briefly");
        check(!flick.owns(1), "coasting is independent of the released contact");
        for (int i = 1; i <= 19; i++)
            flick.coast(start + 12_000_000L + i * 16_000_000L, sink);
        float tail = 0f;
        for (int i = firstTail; i < ys.size(); i++) tail += ys.get(i);
        check(tail >= 300f && tail <= 511f && phases.get(phases.size() - 1) == TrackpadScroll.ENDED,
                "coast continues in the right direction, within its distance and lifetime");
        check(!flick.coast(start + 500_000_000L, sink), "no events after the deadline");
    }
}
