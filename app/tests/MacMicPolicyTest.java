// SPDX-License-Identifier: GPL-3.0-or-later

package dev.idroid.panel;

import static dev.idroid.panel.MacMicPolicy.*;

public final class MacMicPolicyTest {
    private static void check(boolean ok, String message) {
        if (!ok) throw new AssertionError(message);
    }

    public static void main(String[] args) {
        Window w = new Window();
        check(!w.allowed(0), "starts closed");
        w.focus(true);
        check(!w.obscure(100), "an idle panel cannot start under a popup");
        w.focus(true);
        w.wrote(150);
        check(w.obscure(200) && w.allowed(9513), "9.3 s reconnect popup");
        w.wrote(10000);
        check(w.obscure(10100) && !w.allowed(12200), "no extension on another callback");
        w.focus(true);
        w.wrote(13000);
        check(w.obscure(13001), "another popup");
        w.idle();
        check(!w.allowed(13002), "demand stopped while covered");
        w.focus(true);
        w.wrote(14000);
        check(!w.obscure(14201), "stale samples cannot authorize capture");
        w.focus(false);
        check(!w.allowed(14202), "screen off, PiP, leave or stop");
        w.focus(true);
        w.wrote(15000);
        check(w.obscure(15001), "ongoing stream");
        w.focus(true);
        check(w.allowed(30000), "resume cancels timeout");
        check(load(null, true) == Mode.HEADSET, "old headset-only preference");
        check(load(null, false) == Mode.SYSTEM, "old system preference");
        check(load("AUTO", true) == Mode.AUTO, "explicit automatic selection");
        check(load("unknown", true) == Mode.HEADSET, "no implicit microphone fallback");
        MacMicPolicy p = new MacMicPolicy(Mode.AUTO);
        check(p.target(0) == BUILTIN, "start without headset");
        check(p.target(31) == 31 && p.target(31) == 31, "connected");
        check(p.target(0) == BUILTIN && p.target(32) == 32, "disconnect and reconnect");
        p.failed(32);
        check(p.target(32) == BUILTIN && p.target(32) == BUILTIN, "failed route stays stable");
        check(p.target(0) == BUILTIN && p.target(32) == 32, "same port reconnect");
        p.failed(32);
        check(p.target(33) == 33, "replacement headset");
        p.failed(33);
        p.idle();
        check(p.target(33) == 33, "next recording");
        p = new MacMicPolicy(Mode.HEADSET);
        check(p.target(0) == SILENT && p.target(31) == 31, "headset-only connect");
        p.failed(31);
        check(p.target(31) == SILENT && p.target(0) == SILENT, "never open built-in on failure");
        p = new MacMicPolicy(Mode.SYSTEM);
        check(p.target(0) == SYSTEM && p.target(31) == SYSTEM, "leave system routing alone");
    }
}
