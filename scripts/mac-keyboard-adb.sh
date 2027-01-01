#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Explicit per-boot session for a supported tablet and a debuggable build.
# Only control and status go over USB. The coordinator never receives key data.
# Set IDROID_KEYGRAB_SHA256 to the hash of libidroidkeygrab.so from the local build.
# Set IDROID_APP_PACKAGE if testing an applicationId other than dev.idroid.panel.
set -eu
case ${1:-start} in
    start|stop|status) action=${1:-start} ;;
    *) echo "usage: $0 [start|stop|status]" >&2; exit 2 ;;
esac
pkg=${IDROID_APP_PACKAGE:-dev.idroid.panel}
case "$pkg" in ''|*[!a-zA-Z0-9_.]*) echo "Invalid IDROID_APP_PACKAGE" >&2; exit 2;; esac
expected=${IDROID_KEYGRAB_SHA256:-}
if [ "$action" = start ]; then
    case "$expected" in ''|*[!0-9a-f]*) echo "Set IDROID_KEYGRAB_SHA256 from the trusted local build" >&2; exit 2;; esac
    test "${#expected}" -eq 64 || exit 2
fi
adb shell -T sh -s "$action" "$pkg" "${expected:--}" <<'DEVICE'
set -eu
pkg=$2
d=cache/idroid-adb-keyboard
test "$(getprop ro.product.device)" = yingtian
app() { run-as "$pkg" "$@"; }
session_live() {
    owner=$(app cat "$d/owner" 2>/dev/null) || return 1
    case "$owner" in ''|*[!0-9]*) return 1;; esac
    ps -p "$owner" -o ARGS | grep -q 'idroid-keyboard-session'
}
held() { ps -A -o COMM | grep -Fq libidroidkeygrab; }
retire() {
    # Removing the published name tells the foreground app to close its writer.
    # Open the old FIFOs briefly to wake any readers waiting for the next launch.
    app test -p "$d/commands" && app test -p "$d/events" || return 1
    old="cache/idroid-keyboard-retiring-$$"
    app mv -T "$d" "$old"
    app sh -c "exec 7<>$old/commands 8<>$old/events; sleep .2"
    app rm -f "$old/commands" "$old/events" "$old/owner"
    app rmdir "$old"
}
case "$1" in
    status)
        if session_live; then echo "Session $owner"
        else echo "No local session"; fi
        if held; then echo "Keyboard worker present"; else echo "No keyboard worker"; fi
        exit 0 ;;
    stop)
        if app test -d "$d"; then retire; fi
        echo "Session stopped"
        exit 0 ;;
esac
if session_live; then
    if ps -p "$owner" -o ARGS | grep -q 'idroid-keyboard-session-v3'; then
        echo "Session $owner already running"
        exit 0
    fi
    echo "Old session $owner. Run stop, then start to upgrade the coordinator." >&2
    exit 1
fi
dumpsys window | grep 'mCurrentFocus=' | grep -F "$pkg/dev.idroid.panel.MainActivity" >/dev/null ||
    { echo "Bring the macOS desktop to the front first" >&2; exit 1; }
app grep -q 'name="capture-keys" value="true"' shared_prefs/mac-controls.xml ||
    { echo "Enable Send all keys to macOS first" >&2; exit 1; }
apk=$(pm path "$pkg")
apk=${apk#package:}
lib=${apk%/base.apk}/lib/arm64/libidroidkeygrab.so
hash=$(sha256sum "$lib")
test "${hash%% *}" = "$3" ||
    { echo "Unexpected keyboard helper version" >&2; exit 1; }
if held; then echo "Stop the existing USB session first" >&2; exit 1; fi
if app test -d "$d"; then retire; fi

# The coordinator waits for the app, not for adb. Only a live, focused guest
# may start a worker. End its input stream on release, client death or EOF.
session=$(cat <<'SESSION'
# idroid-keyboard-session-v3
set -eu
pkg=$2
d=cache/idroid-adb-keyboard
expected=$1
# Package replacement changes the installation directory. Never run a changed
# binary just because its new path came from PackageManager.
resolve_worker() {
    apk=$(pm path "$pkg") || return 1
    case "$apk" in package:/data/app/*/base.apk) ;; *) return 1;; esac
    apk=${apk#package:}
    lib=${apk%/base.apk}/lib/arm64/libidroidkeygrab.so
    digest=$(sha256sum "$lib") || return 1
    [ "${digest%% *}" = "$expected" ]
}
app() { run-as "$pkg" "$@"; }
owns() { [ "$(app cat "$d/owner" 2>/dev/null)" = "$$" ]; }
enabled() { app grep -q 'name="capture-keys" value="true"' shared_prefs/mac-controls.xml; }
foreground() {
    dumpsys window | grep 'mCurrentFocus=' | grep -F "$pkg/dev.idroid.panel.MainActivity" >/dev/null
}
serve() {
    # KeyADB2 waits for the initial count before opening its command writer.
    printf 'n 0\n'
    while IFS= read -r command; do
        case "$command" in 'g '*) ;; *) continue;; esac
        number=${command#g }
        case "$number" in ''|0|*[!0-9]*) continue;; esac
        owns && enabled && resolve_worker && foreground || continue
        # The worker's output goes straight to the private event pipe. Only
        # session commands flow through the shell. No worker runs between grabs.
        {
            printf 'g %s\n' "$number"
            while IFS= read -r next; do
                case "$next" in
                    r) printf 'r\n'; break ;;
                    'g '*) printf '%s\n' "$next" ;;
                esac
            done
        } | "$lib" || return 1
    done
}
pre=$(app mktemp -d cache/idroid-keyboard.XXXXXXXX)
case "$pre" in cache/idroid-keyboard.????????) ;; *) exit 1;; esac
app sh -c "umask 077; mkfifo $pre/commands $pre/events && echo $$ > $pre/owner"
if ! app mv -T "$pre" "$d"; then
    app rm -f "$pre/commands" "$pre/events" "$pre/owner"
    app rmdir "$pre"
    exit 1
fi
# During an in-place update run-as can briefly be unavailable. Keep no
# keyboard open while waiting, and never attach to a replacement session.
still_ours() {
    for pause in 0.1 0.2 0.4 0.8 1.6 2; do
        if owner=$(app cat "$d/owner" 2>/dev/null); then
            [ "$owner" = "$$" ] || return 1
            if enabled && app test -p "$d/commands" && app test -p "$d/events"; then return 0; fi
            # Distinguish a confirmed opt-out from a failed run-as during replacement.
            if app grep -q 'name="capture-keys" value="false"' shared_prefs/mac-controls.xml; then
                return 1
            fi
        fi
        sleep "$pause"
    done
    return 1
}
while still_ours; do
    app cat "$d/commands" | serve | app sh -c "cat > $d/events" || :
    # A fresh pair of readers accepts the next Activity, even after its process changed.
    sleep .15
done
if owns; then
    app rm -f "$d/commands" "$d/events" "$d/owner"
    app rmdir "$d"
fi
SESSION
)
# Separate the local session's lifetime and standard descriptors from adb.
setsid /system/bin/sh -c "$session" idroid-keyboard-session "${hash%% *}" "$pkg" </dev/null >/dev/null 2>&1 &
for attempt in 1 2 3 4 5 6 7 8 9 10; do
    sleep .2
    if session_live && held; then echo "Session $owner, keyboard worker started"; exit 0; fi
done
echo "No active keyboard worker. Check focus, keyboard opt-in and the selected bridge." >&2
exit 1
DEVICE
