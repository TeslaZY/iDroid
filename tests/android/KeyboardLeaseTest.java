// SPDX-License-Identifier: GPL-3.0-or-later
package dev.idroid.panel;

public final class KeyboardLeaseTest {
    private static void check(boolean ok) {
        if (!ok) throw new AssertionError();
    }
    public static void main(String[] args) {
        KeyboardLease lease = new KeyboardLease();
        lease.report(1, 1);
        check(lease.count(1) == 0);
        check(!lease.acknowledge(1, 2) && !lease.acknowledge(0, 0));
        check(lease.acknowledge(1, 1));
        lease.report(1, 1);
        check(lease.count(1) == 1 && lease.count(2) == 0);
        lease.report(1, 0);
        check(lease.count(1) == 0);
        lease.report(1, 2);
        lease.disconnected();
        check(lease.count(1) == 0);
        for (int delay : new int[]{300, 600, 1200, 2400, -1, -1}) {
            check(lease.retryDelay() == delay);
            lease.disconnected();
        }
        lease.resetSession();
        check(lease.retryDelay() == 300);
        check(lease.acknowledge(2, 2) && lease.retryDelay() == 300);
        System.out.println("KeyboardLeaseTest OK");
    }
}
