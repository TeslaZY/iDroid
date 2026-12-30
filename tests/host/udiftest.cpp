// SPDX-License-Identifier: GPL-3.0-or-later

// Host test of kernel/udif.h: the format hdiutil imageinfo -format names from a UDIF image's
// block tables (none valid: not recognized), and the device names diskutil is answered for
// (diskN and diskNs1 only, with or without /dev/).
//   c++ -std=gnu++20 -fno-exceptions -fno-rtti tests/host/udiftest.cpp -o build/host/udiftest

#include "../../kernel/udif.h"

#include <cstdio>
#include <initializer_list>

namespace di = idroid::diskimage;

static int failures;

static void check(const char* what, bool ok) {
  if (!ok) {
    ++failures;
    std::printf("FAIL %s\n", what);
  }
}

static std::string b64(const std::string& in) {
  static const char k[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  std::string out;
  size_t i = 0;
  for (; i + 2 < in.size(); i += 3) {
    uint32_t v = uint32_t(uint8_t(in[i])) << 16 | uint32_t(uint8_t(in[i + 1])) << 8 | uint8_t(in[i + 2]);
    out += k[v >> 18 & 63], out += k[v >> 12 & 63], out += k[v >> 6 & 63], out += k[v & 63];
  }
  if (i + 1 == in.size()) {
    uint32_t v = uint32_t(uint8_t(in[i])) << 16;
    out += k[v >> 18 & 63], out += k[v >> 12 & 63], out += "==";
  } else if (i + 2 == in.size()) {
    uint32_t v = uint32_t(uint8_t(in[i])) << 16 | uint32_t(uint8_t(in[i + 1])) << 8;
    out += k[v >> 18 & 63], out += k[v >> 12 & 63], out += k[v >> 6 & 63], out += '=';
  }
  return out;
}

static void put32(std::string& s, size_t at, uint32_t v) {
  s[at] = char(v >> 24), s[at + 1] = char(v >> 16), s[at + 2] = char(v >> 8), s[at + 3] = char(v);
}

// A blkx entry: a "mish" table of chunks of these types (declaring `declared` chunks).
static std::string entry(std::initializer_list<uint32_t> types, int declared = -1) {
  std::string m(0xCC + 40 * types.size(), '\0');
  m.replace(0, 4, "mish");
  put32(m, 0xC8, declared < 0 ? uint32_t(types.size()) : uint32_t(declared));
  size_t i = 0;
  for (uint32_t t : types) put32(m, 0xCC + 40 * i++, t);
  return "<dict><key>Data</key><data>\n" + b64(m) + "\n</data></dict>";
}

static std::string plist(const std::string& entries) {
  return "<?xml version=\"1.0\"?><plist><dict><key>resource-fork</key><dict><key>blkx</key><array>" + entries +
         "</array></dict></dict></plist>";
}

static void test_formats() {
  check("raw is UDRO", di::udif_format(plist(entry({1, 2, 0xffffffff}))) == "UDRO");
  check("zlib is UDZO", di::udif_format(plist(entry({0x80000005, 0xffffffff}))) == "UDZO");
  check("lzfse is ULFO", di::udif_format(plist(entry({2, 0x80000007}))) == "ULFO");
  check("lzma is ULMO", di::udif_format(plist(entry({1}) + entry({0x80000008}))) == "ULMO");
  check("bzip2 is UDBZ", di::udif_format(plist(entry({0x80000006}))) == "UDBZ");
  check("no plist: not recognized", di::udif_format("").empty());
  check("no blkx: not recognized", di::udif_format(plist("")).empty());
  check("not a mish table: not recognized",
        di::udif_format(plist("<dict><key>Data</key><data>" + b64(std::string(0x100, 'x')) + "</data></dict>")).empty());
  check("cut table: not recognized", di::udif_format(plist(entry({1, 2}, 9))).empty());
  check("empty table: not recognized", di::udif_format(plist(entry({}, 0))).empty());
  check("unclosed data: not recognized", di::udif_format("<data>bWlzaA==").empty());
  check("whole then cut: not recognized", di::udif_format(plist(entry({1}) + entry({1, 2}, 9))).empty());
  check("cut then whole: not recognized", di::udif_format(plist(entry({1, 2}, 9) + entry({1}))).empty());
  check("compressed then cut: not recognized", di::udif_format(plist(entry({0x80000005}) + entry({1}, 7))).empty());
  check("short mish: not recognized", di::udif_format(plist("<dict><key>Data</key><data>" + b64("mish" + std::string(20, '\0')) + "</data></dict>")).empty());
  check("raw then compressed: the compression", di::udif_format(plist(entry({1}) + entry({0x80000007}))) == "ULFO");
  check("compressed then a cut header: not recognized",
        di::udif_format(plist(entry({0x80000005}) + "<dict><key>Data</key><data>" + b64("mis") + "</data></dict>")).empty());
  check("compressed then an empty Data: not recognized",
        di::udif_format(plist(entry({0x80000005}) + "<dict><key>Data</key><data></data></dict>")).empty());
  check("compressed then a self-closing Data: not recognized",
        di::udif_format(plist(entry({0x80000005}) + "<dict><key>Data</key><data/></dict>")).empty());
  check("compressed then an entry with no Data value: not recognized",
        di::udif_format(plist(entry({0x80000005}) + "<dict><key>Data</key><string>x</string></dict>")).empty());
  check("compressed then an entry with no Data key: not recognized",
        di::udif_format(plist(entry({0x80000005}) + "<dict><key>Name</key><string>x</string></dict>")).empty());
  check("compressed then an empty entry: not recognized",
        di::udif_format(plist(entry({0x80000005}) + "<dict/>")).empty());
  check("no blkx key: not recognized", di::udif_format("<plist><dict>" + entry({1}) + "</dict></plist>").empty());
  check("unclosed blkx array: not recognized",
        di::udif_format("<plist><dict><key>blkx</key><array>" + entry({1})).empty());
  check("other data passed over",
        di::udif_format(plist(entry({0x80000005})) + "<key>plst</key><array><dict><data>AAAA</data></dict></array>") == "UDZO");
}

static void test_disk_ids() {
  check("disk4", di::disk_id("disk4") == 4);
  check("disk4s1", di::disk_id("disk4s1") == 4);
  check("/dev/disk12s1", di::disk_id("/dev/disk12s1") == 12);
  check("/dev/disk5", di::disk_id("/dev/disk5") == 5);
  check("disk4s2 refused", di::disk_id("disk4s2") == -1);
  check("disk4suffix refused", di::disk_id("disk4suffix") == -1);
  check("disk4s1x refused", di::disk_id("disk4s1x") == -1);
  check("disk4s12 refused", di::disk_id("disk4s12") == -1);
  check("disk refused", di::disk_id("disk") == -1);
  check("disk-1 refused", di::disk_id("disk-1") == -1);
  check("disk04 refused", di::disk_id("disk04") == -1);
  check("/dev/rdisk4 refused", di::disk_id("/dev/rdisk4") == -1);
  check("/Volumes/x refused", di::disk_id("/Volumes/x") == -1);
  check("huge refused", di::disk_id("disk99999999999") == -1);
}

int main() {
  test_formats();
  test_disk_ids();
  if (failures) return 1;
  std::printf("udiftest ok\n");
  return 0;
}
