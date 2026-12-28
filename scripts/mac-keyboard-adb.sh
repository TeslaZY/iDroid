#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Explicit, single-session keyboard handoff for the local O3 debug build.
# Run from the Mac once iDroid is in front. No key data crosses adb.
set -eu
adb shell -T sh -s <<'DEVICE'
set -eu
pkg=local.xring.o3.idroid
d=cache/idroid-adb-keyboard
test "$(getprop ro.product.device)" = yingtian
dumpsys window | grep 'mCurrentFocus=' | grep -F "$pkg/dev.idroid.panel.MainActivity" >/dev/null ||
  { echo "Bring the macOS desktop to the front first" >&2; exit 1; }
run-as "$pkg" grep -q 'name="capture-keys" value="true"' shared_prefs/mac-controls.xml ||
  { echo "Enable Send all keys to macOS first" >&2; exit 1; }
apk=$(pm path "$pkg")
apk=${apk#package:}
lib=${apk%/base.apk}/lib/arm64/libidroidkeygrab.so
hash=$(sha256sum "$lib")
test "${hash%% *}" = 9da27135d80b9348ddbf3aa9603045ca65dffca7fae3c586bed33d8e1272daad ||
  { echo "Unexpected keyboard helper version" >&2; exit 1; }
if run-as "$pkg" test -d "$d"; then
    if ps -A -o COMM | grep -Fq libidroidkeygrab; then
        echo "A keyboard helper is already running. Leave it connected."
        exit 0
    fi
    # A reboot can leave the two FIFO names behind. Never remove a regular file.
    run-as "$pkg" sh -c "test -p $d/commands && test -p $d/events && rm $d/commands $d/events && rmdir $d"
fi
# Publish both private pipes as a single directory before the observer attaches.
pre=$(run-as "$pkg" mktemp -d cache/idroid-keyboard.XXXXXXXX)
case "$pre" in cache/idroid-keyboard.????????) ;; *) exit 1;; esac
run-as "$pkg" sh -c "umask 077; mkfifo $pre/commands $pre/events"
run-as "$pkg" mv -T "$pre" "$d"
cleanup() {
    run-as "$pkg" test -d "$d" || return 0
    run-as "$pkg" rm -f "$d/commands" "$d/events"
    run-as "$pkg" rmdir "$d"
}
trap cleanup EXIT
echo "ADB keyboard bridge started. Switch off keyboard capture in iDroid to end this session."
run-as "$pkg" cat "$d/commands" | "$lib" | run-as "$pkg" sh -c "cat > $d/events"
DEVICE
