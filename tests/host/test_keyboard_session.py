# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the local session with package-manager doubles, without adb or input devices."""
import pathlib
import subprocess
import unittest


SCRIPT = pathlib.Path(__file__).resolve().parents[2] / 'scripts/mac-keyboard-adb.sh'


class KeyboardSessionTest(unittest.TestCase):
    def test_replacement(self):
        text = SCRIPT.read_text()
        session = text.split("session=$(cat <<'SESSION'\n", 1)[1].split('\nSESSION\n', 1)[0]
        for program in (text, session):
            subprocess.run(['sh', '-n'], input=program, text=True, check=True)
        definitions = session.split('pre=$(app mktemp', 1)[0]
        checks = r"""
pm() { printf 'package:/data/app/%s/base.apk\n' "$generation"; }
sha256sum() { printf '%s  %s\n' "$binary" "$1"; }
generation=first
binary=verified
resolve_worker
test "$lib" = /data/app/first/lib/arm64/libidroidkeygrab.so
generation=second
resolve_worker
test "$lib" = /data/app/second/lib/arm64/libidroidkeygrab.so
binary=changed
if resolve_worker; then exit 2; fi
pm() { return 1; }
if resolve_worker; then exit 3; fi
"""
        subprocess.run(['sh', '-s', 'verified', 'dev.idroid.panel'], input=definitions + checks,
                       text=True, check=True)

    def test_no_grab_while_unfocused_or_disabled(self):
        text = SCRIPT.read_text()
        definitions = text.split("session=$(cat <<'SESSION'\n", 1)[1].split('pre=$(app mktemp', 1)[0]
        checks = r"""
owns() { return 0; }
enabled() { test "$opt" = yes; }
foreground() { test "$front" = yes; }
resolve_worker() { lib=cat; }
opt=no
front=yes
test "$(printf 'g 1\nr\n' | serve)" = "n 0"
opt=yes
front=no
test "$(printf 'g 2\nr\n' | serve)" = "n 0"
front=yes
test "$(printf 'g 3\nr\ng 4\nr\n' | serve)" = "$(printf 'n 0\ng 3\nr\ng 4\nr\n')"
"""
        subprocess.run(['sh', '-s', 'verified', 'dev.idroid.panel'], input=definitions + checks,
                       text=True, check=True)
