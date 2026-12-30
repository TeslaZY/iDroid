// SPDX-License-Identifier: GPL-3.0-or-later

// Interface and routing queries for configd and getifaddrs. Layouts and numbers are
// Darwin arm64's, from XNU bsd/net/{if,if_var,if_mib,if_media,if_dl,route}.h and
// bsd/sys/sockio.h. The single Ethernet interface has the index NECP reports.
#include <arpa/inet.h>
#include <cerrno>
#include <ifaddrs.h>
#include <linux/rtnetlink.h>
#include <net/if.h>
#include <poll.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>

#include <algorithm>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <vector>

#include "darwin.h"
#include "device_id.h"
#include "identity.h"
#include "path.h"
#include "network_route.h"
#include "proc.h"
#include "trap.h"
#include "wifi.h"

namespace idroid::trap {
namespace {
namespace d = idroid::darwin;

struct NetIfInfo {
  uint32_t addr = 0, mask = 0, gateway = 0;  // network byte order
  bool has_default = false;
  bool point_to_point = false;
};

int en0_flags(const NetIfInfo& info) {
  bool up = info.addr != 0;
  if (!up && wifi::enabled()) up = wifi::powered();
  int flags = up ? 0x8863 : 0x8822;
  if (info.point_to_point) {
    // Darwin bsd/net/if.h: a point-to-point IP tunnel has no IPv4 broadcast.
    flags = (flags & ~0x2) | 0x10;
  }
  return flags;
}

// Check the interface backing the exact Android source selected by the socket.
// A direct default route alone does not distinguish a TUN link from Ethernet.
bool is_point_to_point(unsigned index) {
  ifreq req{};
  if (!index || !if_indextoname(index, req.ifr_name)) return false;
  int fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
  if (fd < 0) return false;
  bool result = ioctl(fd, SIOCGIFFLAGS, &req) == 0 && (req.ifr_flags & IFF_POINTOPOINT);
  close(fd);
  return result;
}

int64_t netlink_monotonic_us() {
  timespec now{};
  if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return -1;
  return static_cast<int64_t>(now.tv_sec) * 1'000'000LL + now.tv_nsec / 1'000LL;
}

bool netlink_set_remaining_timeout(int fd, int opt, int64_t deadline) {
  const int64_t now = netlink_monotonic_us();
  if (now < 0 || now >= deadline) {
    errno = EAGAIN;
    return false;
  }
  const int64_t left = deadline - now;
  const timeval tv{
      static_cast<time_t>(left / 1'000'000LL),
      static_cast<suseconds_t>(left % 1'000'000LL),
  };
  return setsockopt(fd, SOL_SOCKET, opt, &tv, sizeof tv) == 0;
}

// Without a panel (shell and local targets), ask Linux for this route's gateway. A
// direct route, e.g. a cellular or CLAT link, need not have a gateway. Never guess one.
uint32_t gateway_to(uint32_t dest, uint32_t src) {
  int fd = socket(AF_NETLINK, SOCK_RAW | SOCK_CLOEXEC, NETLINK_ROUTE);
  if (fd < 0) return 0;
  struct Request {
    nlmsghdr hdr;
    rtmsg rt;
    struct { rtattr attr; uint32_t addr; } dst, from;
  } req{};
  req.hdr.nlmsg_len = sizeof req;
  req.hdr.nlmsg_type = RTM_GETROUTE;
  req.hdr.nlmsg_flags = NLM_F_REQUEST;
  req.rt.rtm_family = AF_INET;
  req.rt.rtm_src_len = req.rt.rtm_dst_len = 32;
  req.dst = {{sizeof req.dst, RTA_DST}, dest};
  req.from = {{sizeof req.from, RTA_SRC}, src};
  sockaddr_nl kernel{};
  kernel.nl_family = AF_NETLINK;
  constexpr int64_t kBudgetUs = 50'000LL;
  const int64_t start = netlink_monotonic_us();
  alignas(nlmsghdr) uint8_t buf[4096];
  ssize_t n = -1;
  if (start >= 0) {
    const int64_t deadline = start + kBudgetUs;
    bool sent = false;
    while (netlink_set_remaining_timeout(fd, SO_SNDTIMEO, deadline)) {
      ssize_t w = sendto(fd, &req, sizeof req, 0, reinterpret_cast<sockaddr*>(&kernel), sizeof kernel);
      if (w < 0 && errno == EINTR) continue;
      sent = w == static_cast<ssize_t>(sizeof req);
      break;
    }
    if (sent) {
      while (netlink_set_remaining_timeout(fd, SO_RCVTIMEO, deadline)) {
        n = recv(fd, buf, sizeof buf, 0);
        if (n < 0 && errno == EINTR) continue;
        break;
      }
    }
  }
  close(fd);
  auto* h = reinterpret_cast<nlmsghdr*>(buf);
  if (n < static_cast<ssize_t>(NLMSG_LENGTH(sizeof(rtmsg))) || h->nlmsg_type != RTM_NEWROUTE ||
      h->nlmsg_len > n || h->nlmsg_len < NLMSG_LENGTH(sizeof(rtmsg))) return 0;
  if (reinterpret_cast<rtmsg*>(NLMSG_DATA(h))->rtm_type != RTN_UNICAST) return 0;
  int len = static_cast<int>(RTM_PAYLOAD(h));
  for (auto* a = RTM_RTA(NLMSG_DATA(h)); RTA_OK(a, len); a = RTA_NEXT(a, len)) {
    if (a->rta_type == RTA_GATEWAY && RTA_PAYLOAD(a) == 4) {
      uint32_t gw;
      memcpy(&gw, RTA_DATA(a), sizeof gw);
      return gw;
    }
  }
  return 0;
}

// The same effective route as Network.framework's NECP path, including CLAT
// and VPNs. The UDP connect sends no packet.
uint32_t ipv4_source(uint32_t destination) {
  int fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
  if (fd < 0) return 0;
  sockaddr_in dest{}, src{};
  dest.sin_family = AF_INET;
  dest.sin_port = htons(80);
  dest.sin_addr.s_addr = destination;
  socklen_t len = sizeof src;
  bool ok = !connect(fd, reinterpret_cast<sockaddr*>(&dest), sizeof dest) &&
            !getsockname(fd, reinterpret_cast<sockaddr*>(&src), &len);
  close(fd);
  return ok ? src.sin_addr.s_addr : 0;
}

NetIfInfo net_if_info() {
  const auto route = network_route();
  if (!route.addr) return {};
  if (route.published) {
    const bool has_default = (route.flags & 1) != 0;
    // macOS IPConfiguration uses the point-to-point path for a routed tunnel.
    // The associated Android Wi-Fi radio remains a separate control-plane view.
    const bool point_to_point = has_default && !route.gateway && identity::mac() &&
                                is_point_to_point(route.flags >> 8);
    return {route.addr, route.mask, route.gateway, has_default, point_to_point};
  }
  NetIfInfo info{route.addr};
  const uint32_t dest = htonl(0xc0000201);

  // A stacked CLAT link can supply IPv4 while LinkProperties lists only
  // the parent IPv6 link. Match the actual source on Linux in that case
  // and during handover. Never borrow a different interface's prefix.
  bool found = false;
  ifaddrs* list = nullptr;
  if (!getifaddrs(&list)) {
    for (auto* i = list; i; i = i->ifa_next) {
      if (!i->ifa_addr || i->ifa_addr->sa_family != AF_INET || !i->ifa_netmask ||
          reinterpret_cast<sockaddr_in*>(i->ifa_addr)->sin_addr.s_addr != info.addr) continue;
      found = true;
      info.mask = reinterpret_cast<sockaddr_in*>(i->ifa_netmask)->sin_addr.s_addr;
      break;
    }
    freeifaddrs(list);
  }
  if (!found) return {};
  // route.addr came from ipv4_source(192.0.2.1), so Linux already routes Internet
  // traffic on this interface even when Android SELinux or netd fwmark policy
  // routing prevents RTM_GETROUTE from returning a route.
  info.has_default = true;
  info.gateway = gateway_to(dest, info.addr);
  return info;
}

Sys read_blob(const void* data, uint64_t len, uint64_t oldp, uint64_t oldlenp) {
  if (!oldlenp) return oldp ? Sys::fail(d::EFAULT_) : Sys::ok();
  uint64_t cap = 0;
  if (oldp && !copy_in(&cap, oldlenp, sizeof cap)) return Sys::fail(d::EFAULT_);
  if (!copy_out(oldlenp, &len, sizeof len)) return Sys::fail(d::EFAULT_);
  if (oldp && cap < len) return Sys::fail(d::ENOMEM_);
  if (oldp && len && !copy_out(oldp, data, len)) return Sys::fail(d::EFAULT_);
  return Sys::ok();
}

void put_sin(uint8_t* dst, uint32_t ip) {
  memset(dst, 0, 16);
  dst[0] = 16;
  dst[1] = 2;  // Darwin AF_INET
  memcpy(dst + 4, &ip, 4);
}

constexpr uint16_t kEn0Index = 4;
constexpr uint32_t kLoopbackMtu = 16384;
constexpr uint32_t kLoopbackHostFlags = 0x200005u;  // UP | HOST | LOCAL
constexpr uint32_t kLoopbackV4Flags = kLoopbackHostFlags | 0x10000000u;  // ROUTER
constexpr uint32_t kLoopbackV6Flags = kLoopbackHostFlags | 0x400u;  // LLINFO
constexpr uint8_t kLoopbackV6[16] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1};

struct In6Addr {
  uint8_t addr[16], mask[16];
};

// The IPv6 addresses of the host interface behind en0.
std::vector<In6Addr> en0_ipv6() {
  std::vector<In6Addr> found;
  const uint32_t host = net_guest_ifindex_to_host(kEn0Index);
  char name[IF_NAMESIZE];
  if (host <= 1 || !if_indextoname(host, name)) return found;
  ifaddrs* list = nullptr;
  if (getifaddrs(&list)) return found;
  for (auto* i = list; i; i = i->ifa_next) {
    if (!i->ifa_addr || i->ifa_addr->sa_family != AF_INET6 || !i->ifa_netmask || strcmp(i->ifa_name, name))
      continue;
    In6Addr a;
    memcpy(a.addr, &reinterpret_cast<sockaddr_in6*>(i->ifa_addr)->sin6_addr, 16);
    memcpy(a.mask, &reinterpret_cast<sockaddr_in6*>(i->ifa_netmask)->sin6_addr, 16);
    found.push_back(a);
  }
  freeifaddrs(list);
  return found;
}

// Darwin sockaddr_in6 (28 bytes).
void put_sin6(uint8_t* dst, const uint8_t* addr, uint32_t scope) {
  memset(dst, 0, 28);
  dst[0] = 28;
  dst[1] = 30;  // Darwin AF_INET6
  memcpy(dst + 8, addr, 16);
  memcpy(dst + 24, &scope, 4);
}

// Darwin RTM_GET for the two localhost addresses. Requests for other routes
// and route changes retain the existing acknowledgement behavior.
void loopback_route_reply(std::vector<uint8_t>& packet) {
  constexpr size_t header = 92;  // rt_msghdr
  constexpr uint32_t dst = 0x01, gateway = 0x02, ifp = 0x10, ifa = 0x20;
  if (packet[3] != 4 /* RTM_GET */ || packet.size() < header + 16) return;
  uint16_t index;
  uint32_t addresses;
  memcpy(&index, packet.data() + 4, sizeof index);
  memcpy(&addresses, packet.data() + 12, sizeof addresses);
  if ((index && index != 1) || !(addresses & dst)) return;

  const uint8_t* requested = packet.data() + header;
  constexpr uint8_t ipv4[4] = {127, 0, 0, 1};
  const bool local4 = requested[0] == 16 && requested[1] == 2 &&
                      !memcmp(requested + 4, ipv4, sizeof ipv4);
  const bool local6 = packet.size() >= header + 28 && requested[0] == 28 &&
                      requested[1] == 30 && !memcmp(requested + 8, kLoopbackV6, sizeof kLoopbackV6);
  if (!local4 && !local6) return;

  const bool include_interface = addresses & (ifp | ifa);
  const size_t addr_len = local4 ? 16 : 28;
  constexpr size_t link_len = 20;
  packet.resize(header);
  packet.resize(header + 2 * addr_len + (include_interface ? link_len + addr_len : 0), 0);
  uint16_t length = static_cast<uint16_t>(packet.size());
  index = 1;
  const uint32_t flags = local4 ? kLoopbackV4Flags : kLoopbackV6Flags;
  addresses = dst | gateway | (include_interface ? ifp | ifa : 0);
  memcpy(packet.data(), &length, sizeof length);
  memcpy(packet.data() + 4, &index, sizeof index);
  memcpy(packet.data() + 8, &flags, sizeof flags);
  memcpy(packet.data() + 12, &addresses, sizeof addresses);
  memset(packet.data() + 28, 0, header - 28);    // rtm_use, rtm_inits and rtm_rmx
  memcpy(packet.data() + 40, &kLoopbackMtu, sizeof kLoopbackMtu);  // rtm_rmx.rmx_mtu

  uint8_t* endpoint = packet.data() + header;
  if (local4) put_sin(endpoint, htonl(0x7f000001u));
  else put_sin6(endpoint, kLoopbackV6, 0);
  memcpy(endpoint + addr_len, endpoint, addr_len);
  if (include_interface) {
    uint8_t* link = endpoint + 2 * addr_len;
    link[0] = link_len;
    link[1] = 18;  // AF_LINK
    memcpy(link + 2, &index, sizeof index);
    link[4] = 24;  // IFT_LOOP
    link[5] = 3;
    memcpy(link + 8, "lo0", 3);
    memcpy(link + link_len, endpoint, addr_len);
  }
}

// NET_RT_IFLIST (op == 3) and NET_RT_IFLIST2 (op == 6): Darwin arm64 interface
// enumeration for getifaddrs(), if_nameindex(), mDNSResponder, and configd.
void interface_stats(uint8_t* data, bool wide, bool loopback) {
  auto& io = proc::transfers();
  uint64_t ipkts = (loopback ? io.lo_packets_in : io.packets_in).load(std::memory_order_relaxed);
  uint64_t opkts = (loopback ? io.lo_packets_out : io.packets_out).load(std::memory_order_relaxed);
  uint64_t ibytes = (loopback ? io.lo_received : io.received).load(std::memory_order_relaxed);
  uint64_t obytes = (loopback ? io.lo_sent : io.sent).load(std::memory_order_relaxed);
  if (wide) {
    memcpy(data + 24, &ipkts, 8);
    memcpy(data + 40, &opkts, 8);
    memcpy(data + 64, &ibytes, 8);
    memcpy(data + 72, &obytes, 8);
  } else {
    uint32_t ip32 = static_cast<uint32_t>(ipkts);
    uint32_t op32 = static_cast<uint32_t>(opkts);
    uint32_t ib32 = static_cast<uint32_t>(ibytes);
    uint32_t ob32 = static_cast<uint32_t>(obytes);
    memcpy(data + 20, &ip32, 4);
    memcpy(data + 28, &op32, 4);
    memcpy(data + 40, &ib32, 4);
    memcpy(data + 44, &ob32, 4);
  }
}

Sys net_rt_iflist(int af, int op, int idx_filter, uint64_t oldp, uint64_t oldlenp) {
  if (!oldlenp) return oldp ? Sys::fail(d::EFAULT_) : Sys::ok();
  const NetIfInfo info = net_if_info();
  const auto link = wifi::carplay_link();
  const uint8_t* en0_mac = device_id::mac_wifi();
  const std::vector<In6Addr> en0_v6 = (af == 0 || af == 30) ? en0_ipv6() : std::vector<In6Addr>{};

  std::vector<uint8_t> out;
  out.reserve(512);
  auto append_ipv4_addr = [&](uint16_t index, uint32_t ip_be, uint32_t mask_be, bool has_brd) {
    // RTM_NEWADDR: ifa_msghdr then its sockaddrs in RTA bit order.
    // configd reads the destination on loopback as well as the broadcast
    // address on Ethernet. Both occupy the RTA_BRD slot in RTM_NEWADDR.
    const bool loopback = index == 1;
    // Darwin trims the /8 loopback netmask to the first address byte,
    // then rounds the record's netmask slot to the next 4-byte boundary.
    const size_t netmask_len = loopback ? 8 : 16;
    const size_t amsg_len = 20 + netmask_len + 2 * 16;
    size_t abase = out.size();
    out.resize(abase + amsg_len, 0);
    uint8_t* a = out.data() + abase;
    uint16_t alen16 = static_cast<uint16_t>(amsg_len);
    memcpy(a + 0, &alen16, 2);
    a[2] = 5;     // RTM_VERSION
    a[3] = 0x0c;  // RTM_NEWADDR
    int32_t aaddrs = 0x04 | 0x20 | 0x80;  // RTA_NETMASK | RTA_IFA | RTA_BRD
    memcpy(a + 4, &aaddrs, 4);
    int32_t aflags = loopback ? 1 : 0;  // IFA_ROUTE
    memcpy(a + 8, &aflags, 4);
    memcpy(a + 12, &index, 2);
    uint8_t netmask[16];
    put_sin(netmask, mask_be);
    if (loopback) netmask[0] = 5;
    memcpy(a + 20, netmask, netmask_len);
    put_sin(a + 20 + netmask_len, ip_be);
    put_sin(a + 36 + netmask_len, has_brd ? ip_be | ~mask_be : ip_be);
  };
  auto append_ipv6_addr = [&](uint16_t index, const In6Addr& v6) {
    const bool loopback = index == 1;
    const size_t amsg_len = 20 + (loopback ? 3 : 2) * 28;
    size_t abase = out.size();
    out.resize(abase + amsg_len, 0);
    uint8_t* a = out.data() + abase;
    uint16_t alen16 = static_cast<uint16_t>(amsg_len);
    memcpy(a + 0, &alen16, 2);
    a[2] = 5;     // RTM_VERSION
    a[3] = 0x0c;  // RTM_NEWADDR
    int32_t aaddrs = 0x04 | 0x20 | (loopback ? 0x80 : 0);  // RTA_NETMASK | RTA_IFA | RTA_BRD
    memcpy(a + 4, &aaddrs, 4);
    int32_t aflags = loopback ? 1 : 0;  // IFA_ROUTE
    memcpy(a + 8, &aflags, 4);
    memcpy(a + 12, &index, 2);
    put_sin6(a + 20, v6.mask, 0);
    bool link_local = v6.addr[0] == 0xfe && (v6.addr[1] & 0xc0) == 0x80;
    put_sin6(a + 48, v6.addr, link_local ? index : 0);
    if (loopback) put_sin6(a + 76, v6.addr, 0);
  };
  auto append_if = [&](uint16_t index, const char* ifname, uint8_t iftype, int32_t flags,
                       uint32_t mtu, const uint8_t* mac, uint8_t mac_len, bool has_ipv4,
                       uint32_t ip_be, uint32_t mask_be, bool has_brd) {
    if (idx_filter && idx_filter != index) return;
    // Darwin arm64 ABI: if_msghdr (112B) or if_msghdr2 (160B) followed by sockaddr_dl.
    const bool v2 = (op == 6);
    const size_t hdr_len = v2 ? 160 : 112;
    const size_t sdl_len = index == 1 ? 20 : 24;
    const size_t msg_len = hdr_len + sdl_len;
    size_t base = out.size();
    out.resize(base + msg_len, 0);
    uint8_t* m = out.data() + base;
    uint16_t msglen16 = static_cast<uint16_t>(msg_len);
    memcpy(m + 0, &msglen16, 2);
    m[2] = 5;                       // RTM_VERSION
    m[3] = v2 ? 0x12 : 0x0e;        // RTM_IFINFO2 / RTM_IFINFO
    int32_t addrs = 0x10;           // RTA_IFP
    memcpy(m + 4, &addrs, 4);
    memcpy(m + 8, &flags, 4);
    memcpy(m + 12, &index, 2);
    // if_data sits at offset 16 (RTM_IFINFO) or offset 32 (RTM_IFINFO2).
    uint8_t* id = m + (v2 ? 32 : 16);
    id[0] = iftype;                 // ifi_type
    id[3] = mac_len;                // ifi_addrlen
    id[4] = index == 1 ? 4 : 14;    // ifi_hdrlen: loopback AF header or Ethernet header
    memcpy(id + 8, &mtu, 4);        // ifi_mtu
    if (index == 1 || index == 4) interface_stats(id, v2, index == 1);
    // sockaddr_dl (AF_LINK = 18), aligned to 4 bytes.
    uint8_t* sdl = m + hdr_len;
    size_t nlen = strlen(ifname);
    sdl[0] = static_cast<uint8_t>(sdl_len);
    sdl[1] = 18;  // AF_LINK
    memcpy(sdl + 2, &index, 2);
    sdl[4] = iftype;
    sdl[5] = static_cast<uint8_t>(nlen);
    sdl[6] = mac_len;
    sdl[7] = 0;
    memcpy(sdl + 8, ifname, nlen);
    if (mac && mac_len) memcpy(sdl + 8 + nlen, mac, mac_len);

    if (af == 0 || af == 2) {  // AF_UNSPEC or AF_INET
      // When a scoped Wireless CarPlay Wi-Fi link is active beside cellular, expose its
      // IPv4 address on en0 first so CoreUtils SocketGetInterfaceInfo matches sockets bound
      // to wlan0, while preserving the default route's address for cellular sockets.
      if (index == kEn0Index && link) {
        append_ipv4_addr(index, link.local, link.mask, link.mask != UINT32_MAX);
        // Keep mDNSResponder advertising only the CarPlay Wi-Fi address on en0 so
        // head units resolving _carplay-ctrl._tcp never receive a cellular IP.
        if (has_ipv4 && ip_be != link.local && !link.mdns_responder)
          append_ipv4_addr(index, ip_be, mask_be, has_brd);
      } else if (has_ipv4) {
        append_ipv4_addr(index, ip_be, mask_be, has_brd);
      }
    }
    if (af == 0 || af == 30) {
      if (index == 1) {
        In6Addr loopback{};
        loopback.addr[15] = 1;
        memset(loopback.mask, 0xff, sizeof loopback.mask);
        append_ipv6_addr(index, loopback);
      } else if (index == kEn0Index) {
        // CoreUtils' SocketGetInterfaceInfo looks up the host address used by
        // the guest socket. Link-local addresses carry the guest scope.
        for (const auto& v6 : en0_v6) append_ipv6_addr(index, v6);
      }
    }
  };

  append_if(1, "lo0", 0x18 /* IFT_LOOP */, 0x8049, 16384, nullptr, 0, true,
            htonl(0x7f000001u), htonl(0xff000000u), false);
  append_if(4, "en0", 0x06 /* IFT_ETHER */, en0_flags(info), 1500, en0_mac, 6,
            info.addr != 0, info.addr, info.mask, !info.point_to_point && info.mask != UINT32_MAX);

  return read_blob(out.data(), out.size(), oldp, oldlenp);
}

// NET_RT_DUMP (op == 1), NET_RT_DUMP2 (op == 7), and NET_RT_FLAGS[_PRIV] (op == 2, 10):
// Darwin arm64 routing table dump (XNU bsd/net/route.h rt_msghdr / rt_msghdr2, 92 bytes).
// The loopback routes are present independently of en0's default route.
Sys net_rt_dump(int af, int op, int flags_arg, uint64_t oldp, uint64_t oldlenp) {
  if (!oldlenp) return oldp ? Sys::fail(d::EFAULT_) : Sys::ok();
  const NetIfInfo info = net_if_info();
  std::vector<uint8_t> out;
  const bool v2 = op == 7;
  const auto want = [&](uint32_t flags) { return (op != 2 && op != 10) || (flags & flags_arg) != 0; };
  constexpr size_t kHdrLen = 92;
  auto append_route = [&](uint16_t index, uint32_t flags, uint32_t addrs, uint32_t mtu, size_t body) {
    const size_t base = out.size();
    const uint16_t msglen16 = static_cast<uint16_t>(kHdrLen + body);
    out.resize(base + msglen16, 0);
    uint8_t* m = out.data() + base;
    memcpy(m + 0, &msglen16, 2);
    m[2] = 5;                             // RTM_VERSION
    m[3] = v2 ? 0x14 : 0x04;              // RTM_GET2 / RTM_GET
    memcpy(m + 4, &index, 2);
    memcpy(m + 8, &flags, 4);
    memcpy(m + 12, &addrs, 4);
    if (v2) {
      int32_t refcnt = 1;
      memcpy(m + 16, &refcnt, 4);
    }
    memcpy(m + 40, &mtu, 4);
    return m + kHdrLen;
  };
  constexpr uint32_t kDestinationGateway = 0x03;  // RTA_DST | RTA_GATEWAY
  constexpr uint32_t kNetmask = 0x04;
  constexpr uint32_t kInterfaceAddress = 0x20;
  const uint32_t default_flags = 0x1 | 0x40 | 0x800 | (info.gateway ? 0x2 : 0);
  if (want(default_flags) && info.addr && info.has_default && (af == 0 || af == 2)) {
    const size_t gwlen = info.gateway ? 16 : 20;  // sockaddr_in or sockaddr_dl
    uint8_t* dst = append_route(kEn0Index, default_flags, kDestinationGateway | kNetmask,
                                0, 16 + gwlen + 16);
    put_sin(dst, 0);
    uint8_t* gw = dst + 16;
    if (info.gateway) {
      put_sin(gw, info.gateway);
    } else {
      // A direct route names the link in RTA_GATEWAY without RTF_GATEWAY.
      gw[0] = static_cast<uint8_t>(gwlen);
      gw[1] = 18;  // AF_LINK
      memcpy(gw + 2, &kEn0Index, 2);
      gw[4] = 6;   // IFT_ETHER
    }
    put_sin(gw + gwlen, 0);              // NETMASK: 0.0.0.0
  }
  if (af == 0 || af == 2) {
    // Darwin encodes the /8 netmask as a compact sockaddr padded to 4 bytes.
    constexpr uint8_t mask[] = {5, 0xff, 0xff, 0xff, 0xff, 0, 0, 0};
    constexpr uint32_t subnet_flags = 0x901;  // UP | CLONING | STATIC
    const uint32_t local = htonl(0x7f000001u);
    if (want(subnet_flags)) {
      uint8_t* dst = append_route(1, subnet_flags, kDestinationGateway | kNetmask | kInterfaceAddress,
                                  kLoopbackMtu, 3 * 16 + sizeof mask);
      put_sin(dst, htonl(0x7f000000u));
      put_sin(dst + 16, local);
      memcpy(dst + 32, mask, sizeof mask);
      put_sin(dst + 32 + sizeof mask, local);
    }
    if (want(kLoopbackV4Flags)) {
      uint8_t* dst = append_route(1, kLoopbackV4Flags, kDestinationGateway | kInterfaceAddress,
                                  kLoopbackMtu, 3 * 16);
      put_sin(dst, local);
      put_sin(dst + 16, local);
      put_sin(dst + 32, local);
    }
  }
  if ((af == 0 || af == 30) && want(kLoopbackV6Flags)) {
    uint8_t* dst = append_route(1, kLoopbackV6Flags, kDestinationGateway | kInterfaceAddress,
                                kLoopbackMtu, 3 * 28);
    put_sin6(dst,      kLoopbackV6, 0);
    put_sin6(dst + 28, kLoopbackV6, 0);
    put_sin6(dst + 56, kLoopbackV6, 0);
  }
  return read_blob(out.data(), out.size(), oldp, oldlenp);
}

// CTL_NET (4) / PF_LINK (18) / NETLINK_GENERIC (0): Darwin arm64 IFMIB
// (XNU bsd/net/if_mib.h struct ifmibdata with #pragma pack(4) struct if_data64, 180 bytes).
Sys net_if_mib(const int* name, unsigned n, uint64_t oldp, uint64_t oldlenp) {
  if (!oldlenp) return oldp ? Sys::fail(d::EFAULT_) : Sys::ok();
  if (n < 5 || name[2] != 0) return Sys::fail(d::ENOENT_);
  // net.link.generic.system.ifcount (IFMIB_SYSTEM=1, IFMIB_IFCOUNT=1): highest if_index.
  if (n == 5 && name[3] == 1 && name[4] == 1) {
    int32_t ifcount = 4;
    return read_blob(&ifcount, sizeof ifcount, oldp, oldlenp);
  }
  const NetIfInfo info = net_if_info();
  auto append_mib = [&](std::vector<uint8_t>& dst, int idx) {
    // ifmibdata: 52B header + 128B pack(4) if_data64 = 180B.
    constexpr size_t kSize = 180;
    size_t base = dst.size();
    dst.resize(base + kSize, 0);
    uint8_t* p = dst.data() + base;
    const char* ifn = (idx == 1) ? "lo0" : "en0";
    memcpy(p, ifn, strlen(ifn));
    uint32_t flags = (idx == 1) ? 0x8049u : static_cast<uint32_t>(en0_flags(info));
    memcpy(p + 20, &flags, 4);
    uint8_t* d = p + 52;
    d[0] = (idx == 1) ? 0x18 : 0x06;  // ifi_type (IFT_LOOP / IFT_ETHER)
    d[3] = (idx == 1) ? 0 : 6;        // ifi_addrlen
    d[4] = (idx == 1) ? 4 : 14;       // ifi_hdrlen
    uint32_t mtu = (idx == 1) ? 16384u : 1500u;
    memcpy(d + 8, &mtu, 4);
    if (idx == 1 || idx == 4) interface_stats(d, true, idx == 1);
  };
  if (n == 6 && name[3] == 2 && name[5] == 1) {  // IFMIB_IFDATA, idx, IFDATA_GENERAL
    if (name[4] != 1 && name[4] != 4) return Sys::fail(d::ENOENT_);
    std::vector<uint8_t> out;
    append_mib(out, name[4]);
    return read_blob(out.data(), out.size(), oldp, oldlenp);
  }
  if (n == 6 && name[3] == 3 && name[4] == 0 && name[5] == 1) {  // IFMIB_IFALLDATA, 0, IFDATA_GENERAL
    std::vector<uint8_t> out;
    append_mib(out, 1);
    append_mib(out, 4);
    return read_blob(out.data(), out.size(), oldp, oldlenp);
  }
  return Sys::fail(d::ENOENT_);
}

}  // namespace

uint32_t net_ipv4_source() { return ipv4_source(htonl(0xc0000201)); }

Sys net_mib(const int* name, unsigned n, uint64_t oldp, uint64_t oldlenp) {
  if (n == 6 && name[1] == 17 && name[2] == 0) {  // PF_ROUTE
    int af = name[3], op = name[4], arg = name[5];
    if (op == 3 || op == 6) return net_rt_iflist(af, op, arg, oldp, oldlenp);
    if (op == 1 || op == 2 || op == 7 || op == 10) return net_rt_dump(af, op, arg, oldp, oldlenp);
  }
  if (n >= 5 && name[1] == 18) return net_if_mib(name, n, oldp, oldlenp);
  return Sys::fail(d::ENOENT_);
}

// configd listens for route replies. Requests don't alter Android's routing
// table. Return an error if the reply could not be queued.
Sys net_route_write(int fd, uint64_t buf, size_t len) {
  if (len < 92 || len > UINT16_MAX) return Sys::fail(d::EINVAL_);
  std::vector<uint8_t> packet(len);
  if (!copy_in(packet.data(), buf, len)) return Sys::fail(d::EFAULT_);
  uint16_t size;
  memcpy(&size, packet.data(), 2);
  if (size != len || packet[2] != 5) return Sys::fail(d::EINVAL_);
  loopback_route_reply(packet);
  packet[8] |= 0x40;  // RTF_DONE
  int32_t pid = proc::self_pid();
  memcpy(packet.data() + 16, &pid, 4);
  memset(packet.data() + 24, 0, 4);
  ssize_t n = send(fd, packet.data(), packet.size(), MSG_DONTWAIT | MSG_NOSIGNAL);
  return n < 0 ? Sys::fail(d::err(errno)) : Sys::ok(len);
}

// SIOCGIFCONF on Darwin arm64 uses 4-byte packing, including the user pointer.
Sys interface_list(uint64_t arg) {
  struct __attribute__((packed)) IfConf { int32_t size; uint64_t buf; } conf;
  static_assert(sizeof conf == 12);
  if (!copy_in(&conf, arg, sizeof conf)) return Sys::fail(d::EFAULT_);
  if (conf.size < 0) return Sys::fail(d::EINVAL_);
  NetIfInfo en = net_if_info();
  const auto link = wifi::carplay_link();
  uint8_t entries[3][32] = {};
  int count = 0;
  memcpy(entries[count], "lo0", 3);
  put_sin(entries[count] + 16, htonl(0x7f000001));
  count++;
  if (link) {
    memcpy(entries[count], "en0", 3);
    put_sin(entries[count] + 16, link.local);
    count++;
  }
  if (en.addr && en.addr != link.local && !link.mdns_responder) {
    memcpy(entries[count], "en0", 3);
    put_sin(entries[count] + 16, en.addr);
    count++;
  }
  int32_t len = count * 32;
  if (conf.buf) {
    len = std::min(len, conf.size / 32 * 32);
    if (len && !copy_out(conf.buf, entries, len)) return Sys::fail(d::EFAULT_);
  }
  return copy_out(arg, &len, sizeof len) ? Sys::ok() : Sys::fail(d::EFAULT_);
}

bool net_loopback(const sockaddr_storage& addr);
bool net_multipath(int fd);

// An AF_MULTIPATH socket's dual-stack host socket names an IPv4 peer in IPv6: as IPv4 again.
static void unmap_ipv4(sockaddr_storage& sa, socklen_t& len) {
  if (sa.ss_family != AF_INET6) return;
  sockaddr_in6 in6 = reinterpret_cast<const sockaddr_in6&>(sa);
  if (!IN6_IS_ADDR_V4MAPPED(&in6.sin6_addr)) return;
  sockaddr_in in{};
  in.sin_family = AF_INET;
  in.sin_port = in6.sin6_port;
  memcpy(&in.sin_addr, &in6.sin6_addr.s6_addr[12], 4);
  sa = {};
  memcpy(&sa, &in, sizeof in);
  len = sizeof in;
}

// SIOCGCONNINFO64 (XNU bsd/sys/socket_private.h, so_cinforeq64). Only
// describe established Internet peers. Linux exposes a pending error through
// SO_ERROR just once. Leave it to the guest, even on a failed async connect.
Sys connection_info(int fd, uint64_t arg) {
  struct Request {
    uint32_t cid, flags, index;
    int32_t error;
    uint64_t src;
    uint32_t src_len, pad;
    uint64_t dst;
    uint32_t dst_len, aux_type;
    uint64_t aux;
    uint32_t aux_len, pad2;
  } req;
  static_assert(sizeof req == 64);
  if (!copy_in(&req, arg, sizeof req)) return Sys::fail(d::EFAULT_);
  sockaddr_storage src{}, dst{};
  socklen_t slen = sizeof src, dlen = sizeof dst;
  if (getsockname(fd, reinterpret_cast<sockaddr*>(&src), &slen)) return Sys::fail(d::err(errno));
  if (src.ss_family != AF_INET && src.ss_family != AF_INET6) return Sys::fail(d::ENOTSUP_);
  if (getpeername(fd, reinterpret_cast<sockaddr*>(&dst), &dlen)) return Sys::fail(d::err(errno));
  pollfd pending{fd, 0, 0};
  if (poll(&pending, 1, 0) < 0) return Sys::fail(d::err(errno));
  if (pending.revents & POLLERR) return Sys::fail(d::ENOTSUP_);
  if (net_multipath(fd)) {
    unmap_ipv4(src, slen);
    unmap_ipv4(dst, dlen);
  }
  req.flags = 0x2 | 0x80;  // CIF_CONNECTED | CIF_PREFERRED
  req.index = net_loopback(dst) ? 1 : 4;
  req.error = 0;
  req.aux_type = req.aux_len = 0;
  auto address = [](sockaddr_storage& sa, socklen_t size, uint64_t ptr, uint32_t& len) {
    auto* bytes = reinterpret_cast<uint8_t*>(&sa);
    uint8_t family = sa.ss_family == AF_INET ? 2 : 30;
    bytes[0] = static_cast<uint8_t>(size);
    bytes[1] = family;
    if (ptr && len && !copy_out(ptr, bytes, std::min(size, len))) return false;
    len = size;
    return true;
  };
  if (!address(src, slen, req.src, req.src_len) || !address(dst, dlen, req.dst, req.dst_len) ||
      !copy_out(arg, &req, sizeof req)) return Sys::fail(d::EFAULT_);
  return Sys::ok();
}

bool net_en0_ipv4(uint32_t* addr, uint32_t* mask) {
  NetIfInfo info = net_if_info();
  if (addr) *addr = info.addr;
  if (mask) *mask = info.mask;
  return info.addr != 0;
}

bool net_ioctl(int fd, uint32_t cmd, uint64_t arg, Sys* out) {
  if (cmd == 0xc0407398u) {
    *out = connection_info(fd, arg);
    return true;
  }
  if ((cmd & 0xff00u) != ('i' << 8)) return false;
  int type;
  socklen_t size = sizeof type;
  if (getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &size)) {
    *out = Sys::fail(d::err(errno));
    return true;
  }
  if (cmd == 0xc00c6924u) {
    *out = interface_list(arg);
    return true;
  }
  // A single ifreq (or the same name prefix in the larger requests).
  char name[17] = {};
  if (!copy_in(name, arg, 16)) { *out = Sys::fail(d::EFAULT_); return true; }
  bool lo = !strcmp(name, "lo0");
  if (!lo && strcmp(name, "en0")) { *out = Sys::fail(d::ENXIO_); return true; }
  auto answer = [&](const auto& v) {
    *out = copy_out(arg + 16, &v, sizeof v) ? Sys::ok() : Sys::fail(d::EFAULT_);
    return true;
  };
  int32_t mtu = lo ? 16384 : 1500;
  switch (cmd) {
    case 0xc0206911u:  // SIOCGIFFLAGS
      return answer(static_cast<int16_t>(lo ? 0x8049 : en0_flags(net_if_info())));
    case 0xc0206922u: {  // SIOCGIFDSTADDR: Ethernet is not point-to-point
      if (!lo) { *out = Sys::fail(d::EADDRNOTAVAIL_); return true; }
      uint8_t sa[16];
      put_sin(sa, htonl(0x7f000001));
      return answer(sa);
    }
    case 0xc030694cu: {  // SIOCGIFINFO_IN6, in6_ondireq (bsd/netinet6/nd6.h)
      struct NdInfo {
        uint32_t link_mtu, max_mtu, base_reachable, reachable, retrans, flags;
        int32_t recalc;
        uint8_t hop_limit, received_ra, collisions, pad;
      };
      static_assert(sizeof(NdInfo) == 32);
      uint32_t link = static_cast<uint32_t>(mtu);
      return answer(NdInfo{link, link, 30000, 30000, 1000, 1, 0, 64, 0, 0, 0});
    }
    // SIOCGIFAFLAG_IN6 (in6_ifreq): the addresses listed for en0 are the host's usable
    // ones, none tentative, duplicated or detached.
    case 0xc1206949u: return answer(int32_t{0});
    // The host already owns protocol attachment and autoconfiguration.
    // Acknowledge configd's setup requests only for these two interfaces.
    case 0xc0206950u:  // SIOCPROTOATTACH
    case 0xc0206926u:  // SIOCAUTOADDR
    case 0xc0206928u:  // SIOCARPIPLL
    case 0xc080696eu:  // SIOCPROTOATTACH_IN6_64
    case 0xc0806982u: {  // SIOCLL_START_64
      uint8_t request[128];
      *out = copy_in(request, arg, (cmd >> 16) & 0x1fff) ? Sys::ok() : Sys::fail(d::EFAULT_);
      return true;
    }
    case 0xc0206921u:  // SIOCGIFADDR
    case 0xc0206923u:  // SIOCGIFBRDADDR
    case 0xc0206925u: {  // SIOCGIFNETMASK
      NetIfInfo info = lo ? NetIfInfo{htonl(0x7f000001), htonl(0xff000000), 0} : net_if_info();
      if (auto link = wifi::carplay_link(); !lo && link) {
        info.addr = link.local;
        info.mask = link.mask;
      }
      if (!info.addr || ((lo || info.point_to_point) && cmd == 0xc0206923u)) {
        *out = Sys::fail(d::EADDRNOTAVAIL_);
        return true;
      }
      uint8_t sa[16];
      put_sin(sa, cmd == 0xc0206925u ? info.mask : cmd == 0xc0206923u ? info.addr | ~info.mask : info.addr);
      return answer(sa);
    }
    case 0xc0206933u: return answer(mtu);  // SIOCGIFMTU
    case 0xc0206944u: {  // SIOCGIFDEVMTU
      int32_t devmtu[] = {mtu, 68, mtu};
      return answer(devmtu);
    }
    case 0xc020695bu:  // SIOCGIFCAP
    case 0xc020698eu: return answer(uint64_t{0});  // SIOCGIFEFLAGS
    case 0xc020698au: return answer(lo || net_if_info().addr || wifi::carplay_link() ? 100 : -2);  // SIOCGIFLINKQUALITYMETRIC
    case 0xc02069d9u: return answer(uint64_t{1});  // SIOCGIFGENERATIONID
    case 0xc02069a0u: return answer(uint32_t{!lo && !wifi::carplay_link() && network_route().expensive()});  // SIOCGIFEXPENSIVE
    case 0xc020699fu: {  // SIOCGIFTYPE: IFT, family, subfamily (WIFI=3 when Wi-Fi bridge enabled)
      uint32_t sub = (!lo && wifi::enabled()) ? 3u : 0u;
      uint32_t kind[] = {lo ? 24u : 6u, lo ? 1u : 2u, sub};
      return answer(kind);
    }
    // The functional classification is the one Network.framework already gets
    // from NECP COPY_INTERFACE. It is independent of the Ethernet medium.
    case 0xc02069adu: {  // SIOCGIFFUNCTIONALTYPE
      if (lo) return answer(1u);
      if (wifi::carplay_link()) return answer(3u);  // IFRTYPE_FUNCTIONAL_WIFI_INFRA
      return answer(network_route().functional_type());
    }
    case 0xc02c6938u:  // SIOCGIFMEDIA
    case 0xc02c6948u: {  // SIOCGIFXMEDIA
      if (lo) { *out = Sys::fail(d::ENXIO_); return true; }
      int32_t count;
      uint64_t list;
      if (!copy_in(&count, arg + 32, 4) || !copy_in(&list, arg + 36, 8)) {
        *out = Sys::fail(d::EFAULT_);
        return true;
      }
      const auto route = network_route();
      const auto link = wifi::carplay_link();
      const int32_t media = (link || wifi::control_plane()) ? 0x80 : route.media(wifi::enabled());
      if (count > 0 && list && !copy_out(list, &media, sizeof media)) {
        *out = Sys::fail(d::EFAULT_);
        return true;
      }
      bool up = link || route.addr != 0 || (wifi::enabled() && wifi::associated());
      int32_t result[] = {media, 0, up ? 3 : 1, up ? media : 0, 1};
      return answer(result);
    }
    default: return false;
  }
}
}  // namespace idroid::trap
