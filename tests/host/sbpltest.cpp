// SPDX-License-Identifier: GPL-3.0-or-later

// Host test of kernel/sbpl.h: the file-write rules of a sandbox-exec profile, as ikernel
// enforces them. The profile is the shape Homebrew 5 gives sandbox-exec to unpack a cask.
//   c++ -std=gnu++20 -fno-exceptions -fno-rtti tests/host/sbpltest.cpp -o build/host/sbpltest

#include "../../kernel/sbpl.h"

#include <cstdio>

namespace sbpl = idroid::sbpl;

static int failures;

static void check(const char* what, bool ok) {
  if (!ok) {
    ++failures;
    std::printf("FAIL %s\n", what);
  }
}

static const char kHomebrew[] = R"SB((version 1)
(debug deny) ; log all denied operations to /var/log/system.log
(deny network-outbound (to unix-socket))
(deny file-read* (subpath "/Users/darwin/Documents"))
(deny network*)
(allow file-read* (subpath "/Volumes/Brave Browser"))
(allow file-write* (subpath "/private/tmp/homebrew-unpack-1"))
(allow file-write-setugid (subpath "/private/tmp/homebrew-unpack-1"))
(allow file-write-mode (subpath "/private/tmp/homebrew-unpack-1"))
(deny file-write* (literal "/opt/homebrew/bin/brew"))
(deny file-write* (subpath "/opt/homebrew/Library"))
(allow file-write* (subpath "/private/tmp/homebrew-sandbox-1"))
(allow network* network-outbound (subpath "/private/tmp/homebrew-sandbox-1"))
(allow file-write*
    (literal "/dev/null")
    (regex #"^/dev/fd/[0-9]+$")
    (regex #"^/dev/tty[a-z0-9]*$")
    )
(allow file-write* (regex #"^/private/var/folders/[^/]+/[^/]+/[C,T]/"))
(deny file-write*) ; deny non-allowlist file write operations
(deny file-write-setugid)
(deny file-write-mode)
(deny mach-lookup)
(allow mach-lookup
    (global-name "com.apple.sysmond")
    )
(allow process-exec
    (literal "/bin/ps")
    (with no-sandbox)
    ) ; allow certain processes running without sandbox
(allow default) ; allow everything else
)SB";

static void test_homebrew() {
  sbpl::Policy p;
  std::string why;
  check("homebrew parses", sbpl::parse(kHomebrew, {}, &p, &why));
  // file-write-setugid and file-write-mode: some writes only, not told apart (file-write* covers them here)
  check("homebrew: its four mode/setugid rules left out", p.unsupported == 4);
  check("brew denied", sbpl::write_denied(p, "/opt/homebrew/bin/brew"));
  check("Library denied", sbpl::write_denied(p, "/opt/homebrew/Library/Homebrew/sandbox.rb"));
  check("elsewhere denied", sbpl::write_denied(p, "/Users/darwin/Desktop/x"));
  check("Applications denied", sbpl::write_denied(p, "/Applications/Brave Browser.app"));
  check("unpack folder allowed", !sbpl::write_denied(p, "/private/tmp/homebrew-unpack-1/Brave Browser.app/Contents"));
  check("unpack folder itself allowed", !sbpl::write_denied(p, "/private/tmp/homebrew-unpack-1"));
  check("a sibling is not the subpath", sbpl::write_denied(p, "/private/tmp/homebrew-unpack-10"));
  check("dev/null allowed", !sbpl::write_denied(p, "/dev/null"));
  check("dev/fd/3 allowed", !sbpl::write_denied(p, "/dev/fd/3"));
  check("dev/fd/x denied", sbpl::write_denied(p, "/dev/fd/x"));
  check("tty allowed", !sbpl::write_denied(p, "/dev/ttys004"));
  check("var/folders T allowed", !sbpl::write_denied(p, "/private/var/folders/ab/cd/T/tmp.1"));
  check("var/folders X denied", sbpl::write_denied(p, "/private/var/folders/ab/cd/X/tmp.1"));
}

static void test_order_and_defaults() {
  sbpl::Policy p;
  check("empty profile", sbpl::parse("(version 1)", {}, &p, nullptr) && !sbpl::write_denied(p, "/a"));

  sbpl::Policy q;
  sbpl::parse("(version 1)(deny default)(allow file-write* (subpath \"/w\"))", {}, &q, nullptr);
  check("deny default denies writes", sbpl::write_denied(q, "/x"));
  check("filtered allow beats deny default", !sbpl::write_denied(q, "/w/f"));

  sbpl::Policy r;
  sbpl::parse("(allow file-write* (subpath \"/a\"))(deny file-write* (subpath \"/a/b\"))", {}, &r, nullptr);
  check("later filtered deny wins", sbpl::write_denied(r, "/a/b/c"));
  check("earlier filtered allow elsewhere", !sbpl::write_denied(r, "/a/c"));

  sbpl::Policy s;
  sbpl::parse("(version 1)(allow default)(deny file-write-mode (subpath \"/k\"))", {}, &s, nullptr);
  check("a mode-only deny does not deny data writes", !sbpl::write_denied(s, "/k/f") && s.unsupported == 1);

  sbpl::Policy t;
  sbpl::parse("(version 1)(deny file-write*)(allow file-write-mode (subpath \"/m\"))", {}, &t, nullptr);
  check("a mode-only allow does not allow data writes", sbpl::write_denied(t, "/m/f") && t.unsupported == 1);

  sbpl::Policy u;
  sbpl::parse("(deny file-write* file-write-mode (literal \"/both\"))(deny file* (literal \"/all\"))", {}, &u, nullptr);
  check("file-write* with others still counts", sbpl::write_denied(u, "/both") && u.unsupported == 0);
  check("file* counts", sbpl::write_denied(u, "/all"));
}

static void test_params_and_unsupported() {
  sbpl::Policy p;
  sbpl::Params params = {{"HOME", "/Users/u"}};
  sbpl::parse("(deny file-write*)(allow file-write* (subpath (string-append (param \"HOME\") \"/out\")))", params, &p,
              nullptr);
  check("param allows", !sbpl::write_denied(p, "/Users/u/out/f"));
  check("param elsewhere denied", sbpl::write_denied(p, "/Users/u/in/f"));

  sbpl::Policy q;
  sbpl::parse("(deny file-write* (vnode-type REGULAR-FILE))(deny file-write* (regex #\"(a|b)\"))", {}, &q, nullptr);
  check("unsupported filters left out", q.unsupported == 2 && q.rules.empty());

  sbpl::Policy r;
  std::string why;
  check("unbalanced refused", !sbpl::parse("(deny file-write*", {}, &r, &why) && !why.empty());
}

static void test_regex() {
  check("anchored", sbpl::regex_match("^/a/[0-9]+$", "/a/12") && !sbpl::regex_match("^/a/[0-9]+$", "/a/12x"));
  check("search", sbpl::regex_match("b+c", "aabbbc") && !sbpl::regex_match("b+c", "aac"));
  check("optional", sbpl::regex_match("^ab?c$", "ac") && sbpl::regex_match("^ab?c$", "abc"));
  check("star", sbpl::regex_match("^a.*z$", "az") && sbpl::regex_match("^a.*z$", "a/b/z"));
  check("negated class", sbpl::regex_match("^[^/]+$", "abc") && !sbpl::regex_match("^[^/]+$", "a/c"));
  check("escaped dot", sbpl::regex_match("^a\\.b$", "a.b") && !sbpl::regex_match("^a\\.b$", "axb"));
  check("groups refused", !sbpl::valid_regex("(a)") && !sbpl::valid_regex("a{2}") && !sbpl::valid_regex("\\d"));
}

int main() {
  test_homebrew();
  test_order_and_defaults();
  test_params_and_unsupported();
  test_regex();
  if (failures) return 1;
  std::printf("sbpltest ok\n");
  return 0;
}
