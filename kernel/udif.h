// SPDX-License-Identifier: GPL-3.0-or-later

// What diskimage.cpp reads of a disk image and of a device name, pure for
// tests/host/udiftest.cpp. The UDIF layout is Apple's published one (TN1150 and the "koly"
// trailer); no code of Apple's.
#pragma once

#include <cstdint>
#include <cstring>
#include <string>
#include <string_view>

namespace idroid::diskimage {

inline uint32_t be32(const unsigned char* p) {
  return uint32_t(p[0]) << 24 | uint32_t(p[1]) << 16 | uint32_t(p[2]) << 8 | p[3];
}
inline uint64_t be64(const unsigned char* p) { return uint64_t(be32(p)) << 32 | be32(p + 4); }

// Base64 (a plist's <data>), white space skipped.
inline std::string base64(std::string_view in) {
  std::string out;
  uint32_t acc = 0;
  int bits = 0;
  for (char c : in) {
    int v = c >= 'A' && c <= 'Z' ? c - 'A' : c >= 'a' && c <= 'z' ? c - 'a' + 26 : c >= '0' && c <= '9' ? c - '0' + 52
          : c == '+' ? 62 : c == '/' ? 63 : -1;
    if (v < 0) continue;
    acc = acc << 6 | uint32_t(v);
    if ((bits += 6) >= 8) out += char(acc >> (bits -= 8) & 0xff);
  }
  return out;
}

// The format hdiutil names a UDIF image by, from the XML property list its koly trailer points
// at: its blkx entries ("mish" block tables, from offset 0xCC 40-byte chunks, their type
// first) say how its data is compressed: ADC UDCO, zlib UDZO, bzip2 UDBZ, LZFSE ULFO, LZMA
// ULMO, none UDRO. Every entry (dict) of the resource fork's blkx array has a Data that is a
// block table: "" unless each has one, and it is whole (a damaged or cut download: a Data key
// or value missing, empty as <data></data> or <data/>, or cut short), as attaching would
// refuse it; data elsewhere (plst, ...) is not looked at.
inline std::string udif_format(std::string_view xml) {
  size_t key = xml.find("<key>blkx</key>");
  if (key == std::string_view::npos) return "";
  size_t open = xml.find("<array>", key), close = open == std::string_view::npos ? open : xml.find("</array>", open);
  if (close == std::string_view::npos) return "";
  std::string_view blkx = xml.substr(open, close - open);
  bool tables = false;
  const char* format = "UDRO";
  if (blkx.find("<dict/>") != std::string_view::npos) return "";
  constexpr std::string_view kData = "<key>Data</key>";
  for (size_t entry = 0; (entry = blkx.find("<dict>", entry)) != std::string_view::npos;) {
    size_t entry_end = blkx.find("</dict>", entry);
    if (entry_end == std::string_view::npos) return "";
    std::string_view dict = blkx.substr(entry, entry_end - entry);
    entry = entry_end;
    size_t key = dict.find(kData);
    if (key == std::string_view::npos) return "";
    size_t at = dict.find_first_not_of(" \t\r\n", key + kData.size());
    if (at == std::string_view::npos || dict.compare(at, 6, "<data>") != 0) return "";
    size_t end = dict.find("</data>", at);
    if (end == std::string_view::npos) return "";
    std::string mish = base64(dict.substr(at + 6, end - at - 6));
    if (mish.size() < 0xCC || mish.compare(0, 4, "mish") != 0) return "";
    const auto* m = reinterpret_cast<const unsigned char*>(mish.data());
    uint32_t chunks = be32(m + 0xC8);
    if (chunks == 0 || 0xCC + 40 * uint64_t(chunks) > mish.size()) return "";
    tables = true;
    for (uint32_t i = 0; i < chunks; ++i) {
      const char* f = nullptr;
      switch (be32(m + 0xCC + 40 * i)) {
        case 0x80000004: f = "UDCO"; break;
        case 0x80000005: f = "UDZO"; break;
        case 0x80000006: f = "UDBZ"; break;
        case 0x80000007: f = "ULFO"; break;
        case 0x80000008: f = "ULMO"; break;
        default: break;
      }
      if (f && strcmp(format, "UDRO") == 0) format = f;  // the first compression met
    }
  }
  return tables ? format : "";
}

// The N of a device an attach printed: diskN or diskNs1 (its one partition), with or without
// /dev/; -1 for any other name (another partition, anything after it).
inline int disk_id(const char* target) {
  const char* p = strncmp(target, "/dev/", 5) == 0 ? target + 5 : target;
  if (strncmp(p, "disk", 4) != 0) return -1;
  p += 4;
  if (*p < '0' || *p > '9' || (*p == '0' && p[1] >= '0' && p[1] <= '9')) return -1;
  long n = 0;
  for (; *p >= '0' && *p <= '9'; ++p)
    if ((n = n * 10 + (*p - '0')) > 1000000) return -1;
  return *p == 0 || strcmp(p, "s1") == 0 ? static_cast<int>(n) : -1;
}

}  // namespace idroid::diskimage
