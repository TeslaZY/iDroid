// SPDX-License-Identifier: GPL-3.0-or-later

// GPU clients are attributed by PID. Resolve the prefix by name, as the
// macOS GPU monitor does, then append the PID to request a kinfo_proc.
#include <sys/sysctl.h>

#include "abi.h"

int main(void) {
  int mib[4] = {0};
  size_t count = 3;
  int rc = sysctlnametomib("kern.proc.pid", mib, &count);
  REC("prefix", "r=%d n=%zu oid=%d.%d.%d", rc, count, mib[0], mib[1], mib[2]);
  if (!rc && count == 3) {
    mib[3] = getpid();
    struct kinfo_proc kp = {0};
    size_t size = sizeof kp;
    rc = sysctl(mib, 4, &kp, &size, NULL, 0);
    REC("lookup", "r=%d size=%zu self=%d", rc, size, kp.kp_proc.p_pid == getpid());
  }
  ABI_END();
  return 0;
}
