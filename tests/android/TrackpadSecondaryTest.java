// SPDX-License-Identifier: GPL-3.0-or-later
package dev.idroid.panel;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

public final class TrackpadSecondaryTest {
    private static void check(boolean ok, String message) {
        if (!ok) throw new AssertionError(message);
    }

    public static void main(String[] args) {
        TrackpadSecondary click = new TrackpadSecondary();
        List<String> edges = new ArrayList<>();
        TrackpadSecondary.Sink sink = (device, down) -> edges.add(device + ":" + down);
        check(click.press(4, sink), "secondary press starts a delay");
        check(!click.press(4, sink) && edges.isEmpty(), "the duplicate Android press stays pending");
        click.cancel(sink);
        click.commit(sink);
        check(edges.isEmpty(), "a swipe classified after press never opens the menu");

        click.press(4, sink);
        click.release(sink);
        check(edges.isEmpty(), "a quick tap still waits for gesture classification");
        click.commit(sink);
        check(edges.equals(Arrays.asList("4:true", "4:false")), "stationary two-finger tap releases as one click");

        click.press(9, sink);
        click.commit(sink);
        check(click.held(9) && !click.held(4), "a held secondary button is device-specific");
        click.release(sink);
        check(edges.get(3).equals("9:false"), "a held secondary click releases normally");
    }
}
