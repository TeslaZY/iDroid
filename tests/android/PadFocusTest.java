// SPDX-License-Identifier: GPL-3.0-or-later

package dev.idroid.panel;

public final class PadFocusTest implements FocusGate.Sink {
    private int requests, releases, ticket, resets;

    @Override public void acquire(int generation) {
        requests++;
        ticket = generation;
    }

    @Override public void release() { releases++; }
    @Override public void reset() { resets++; }

    private static void check(boolean ok, String message) {
        if (!ok) throw new AssertionError(message);
    }

    private void run() {
        FocusGate gate = new FocusGate(this);
        gate.resumed(true);
        check(requests == 0, "activity needs window focus");
        gate.focused(true);
        int old = ticket;
        gate.focused(false);
        gate.captured(true);
        check(!gate.active() && releases == 2 && resets == 1, "reject a late capture after focus loss");
        gate.focused(true);
        gate.timeout(old);
        check(gate.requesting(ticket), "a stale timeout must not cancel a new request");
        gate.captured(true);
        gate.focused(true);
        check(gate.active() && requests == 2, "a repeated focus notification must not recapture");

        check(!gate.ctrl(true, true), "one Ctrl must reach the guest");
        check(gate.ctrl(false, true), "both Ctrl keys release input");
        gate.focused(false);
        gate.focused(true);
        check(gate.manual() && !gate.active() && requests == 2, "manual release persists until a tap");
        gate.resumeCapture();
        gate.captured(true);
        check(gate.active(), "explicit recapture");
        gate.resumed(false);
        check(!gate.active(), "pause releases capture");
        gate.resumed(true);
        gate.captured(true);
        gate.captured(false);
        check(!gate.active() && requests == 4, "do not fight system revocation");
        gate.resumeCapture();
        gate.timeout(ticket);
        check(gate.manual() && !gate.wanted(), "timed out requests stay released");

        gate.resumeCapture();
        gate.captured(true);
        check(!gate.ctrl(false, true), "right Ctrl alone");
        gate.focused(false);
        gate.focused(true);
        gate.captured(true);
        check(!gate.ctrl(true, true), "old Ctrl state cleared on focus loss");
        check(gate.ctrl(false, true), "escape after re-entry");
    }

    public static void main(String[] args) {
        new PadFocusTest().run();
    }
}
