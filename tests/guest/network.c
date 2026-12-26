// SPDX-License-Identifier: GPL-3.0-or-later

// Loopback needs no external network. Pass a port to also fetch a local HTTP test page.
#include <arpa/inet.h>
#include <dispatch/dispatch.h>
#include <errno.h>
#include <fcntl.h>
#include <ifaddrs.h>
#include <mach/mach.h>
#include <Network/Network.h>
#include <sys/fileport.h>
#include <net/if.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <sys/ioctl.h>
#include <sys/sysctl.h>
#include <sys/wait.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>
#include <SystemConfiguration/SystemConfiguration.h>

enum { ip_out_if = 0x25e0 };  // Darwin private IP_OUT_IF

static int loopback_route_dump(int family, int op, int filter, unsigned expected) {
  int mib[] = {CTL_NET, PF_ROUTE, 0, family, op, filter};
  // Offsets from Darwin's rt_msghdr and rt_msghdr2.
  enum { header = 92, local = 0x200000, subnet4 = 1, host4 = 2, host6 = 4 };
  const uint8_t ipv4_subnet[] = {127, 0, 0, 0};
  const uint8_t ipv4_host[] = {127, 0, 0, 1};
  uint8_t data[640];
  size_t len = sizeof data;
  if (sysctl(mib, 6, data, &len, NULL, 0)) return 1;
  unsigned seen = 0;
  for (size_t offset = 0; offset < len;) {
    if (len - offset < header) return 1;
    const uint8_t* entry = data + offset;
    uint16_t length, index;
    uint32_t flags, addrs, mtu;
    memcpy(&length, entry, sizeof length);
    memcpy(&index, entry + 4, sizeof index);
    memcpy(&flags, entry + 8, sizeof flags);
    memcpy(&addrs, entry + 12, sizeof addrs);
    memcpy(&mtu, entry + 40, sizeof mtu);
    if (length < header || length > len - offset) return 1;
    offset += length;
    if (index != 1) continue;
    if (entry[2] != 5 || entry[3] != (op == 7 ? 20 : 4) || mtu != 16384 ||
        (filter && !(flags & filter))) return 1;

    const uint8_t* dst = entry + header;
    unsigned kind;
    if (addrs == 0x27 && family != AF_INET6 && length == header + 56) {
      const uint8_t mask[] = {5, 0xff, 0xff, 0xff, 0xff, 0, 0, 0};
      if (dst[0] != 16 || dst[1] != AF_INET || memcmp(dst + 4, ipv4_subnet, sizeof ipv4_subnet) ||
          memcmp(dst + 32, mask, sizeof mask) || memcmp(dst + 16, dst + 40, 16) ||
          memcmp(dst + 20, ipv4_host, sizeof ipv4_host) || (flags & local)) return 1;
      kind = subnet4;
    } else if (addrs == 0x23 && family != AF_INET6 && length == header + 48) {
      if (dst[0] != 16 || dst[1] != AF_INET || memcmp(dst + 4, ipv4_host, sizeof ipv4_host) ||
          memcmp(dst, dst + 16, 16) || memcmp(dst, dst + 32, 16) || !(flags & local)) return 1;
      kind = host4;
    } else if (addrs == 0x23 && family != AF_INET && length == header + 84) {
      if (dst[0] != 28 || dst[1] != AF_INET6 || memcmp(dst + 8, &in6addr_loopback, 16) ||
          memcmp(dst, dst + 28, 28) || memcmp(dst, dst + 56, 28) || !(flags & local)) return 1;
      kind = host6;
    } else return 1;
    if (seen & kind) return 1;
    seen |= kind;
  }
  return seen != expected;
}

static int loopback_iflist(int op) {
  enum { ifa_header = 20, link_len = 20, ifa_route = 1, addr_bits = 0xa4 };
  int mib[] = {CTL_NET, PF_ROUTE, 0, AF_UNSPEC, op, 1};
  uint8_t data[512];
  size_t len = sizeof data;
  if (sysctl(mib, 6, data, &len, NULL, 0)) return 1;

  // net/if.h: if_msghdr or if_msghdr2, then the link address.
  const size_t if_header = op == 3 ? 112 : 160;
  const size_t if_data_offset = op == 3 ? 16 : 32;
  const size_t ipv4 = if_header + link_len;
  const size_t ipv6 = ipv4 + ifa_header + 8 + 2 * sizeof(struct sockaddr_in);
  const size_t end6 = ipv6 + ifa_header + 3 * sizeof(struct sockaddr_in6);
  if (len < end6) return 1;
  uint16_t msg_len, addr4_len, addr6_len;
  uint32_t flags4, flags6, addrs4, addrs6;
  memcpy(&msg_len, data, sizeof msg_len);
  memcpy(&addr4_len, data + ipv4, sizeof addr4_len);
  memcpy(&addr6_len, data + ipv6, sizeof addr6_len);
  memcpy(&addrs4, data + ipv4 + 4, sizeof addrs4);
  memcpy(&addrs6, data + ipv6 + 4, sizeof addrs6);
  memcpy(&flags4, data + ipv4 + 8, sizeof flags4);
  memcpy(&flags6, data + ipv6 + 8, sizeof flags6);
  return msg_len != ipv4 || data[if_data_offset + 4] != 4 || data[if_header] != link_len ||
         addr4_len != ipv6 - ipv4 || addr6_len != end6 - ipv6 ||
         addrs4 != addr_bits || addrs6 != addr_bits || flags4 != ifa_route || flags6 != ifa_route ||
         data[ipv4 + ifa_header] != 5 || data[ipv4 + ifa_header + 4] != 255 ||
         memcmp(data + end6 - 2 * sizeof(struct sockaddr_in6),
                data + end6 - sizeof(struct sockaddr_in6), sizeof(struct sockaddr_in6));
}

// Darwin arm64 layouts and constants from net/if_mib.h, net/route.h and sys/sockio.h.
// The iOS SDK omits the routing headers. No external connection is required.
static int interfaces(void) {
  struct ifaddrs* list;
  if (getifaddrs(&list)) { perror("getifaddrs"); return 1; }
  int loop = 0, loop6 = 0, link = 0, bad = 0;
  struct in6_addr host_mask;
  memset(&host_mask, 0xff, sizeof host_mask);
  uint32_t ip = 0, mask = 0;
  for (struct ifaddrs* i = list; i; i = i->ifa_next) {
    if (!i->ifa_addr) continue;
    if (!strcmp(i->ifa_name, "lo0") && i->ifa_addr->sa_family == AF_INET)
      loop = ((struct sockaddr_in*)i->ifa_addr)->sin_addr.s_addr == htonl(INADDR_LOOPBACK) &&
             i->ifa_dstaddr && ((struct sockaddr_in*)i->ifa_dstaddr)->sin_addr.s_addr == htonl(INADDR_LOOPBACK);
    if (!strcmp(i->ifa_name, "lo0") && i->ifa_addr->sa_family == AF_INET6) {
      const struct sockaddr_in6* addr = (const struct sockaddr_in6*)i->ifa_addr;
      const struct sockaddr_in6* netmask = (const struct sockaddr_in6*)i->ifa_netmask;
      if (IN6_IS_ADDR_LOOPBACK(&addr->sin6_addr))
        loop6 = addr->sin6_scope_id == 0 && netmask &&
                IN6_ARE_ADDR_EQUAL(&netmask->sin6_addr, &host_mask) &&
                i->ifa_dstaddr && i->ifa_dstaddr->sa_family == AF_INET6 &&
                IN6_IS_ADDR_LOOPBACK(&((const struct sockaddr_in6*)i->ifa_dstaddr)->sin6_addr);
    }
    if (strcmp(i->ifa_name, "en0")) continue;
    if (i->ifa_addr->sa_family == AF_LINK) link = 1;
    if (i->ifa_addr->sa_family == AF_INET) {
      ip = ((struct sockaddr_in*)i->ifa_addr)->sin_addr.s_addr;
      if (i->ifa_netmask) mask = ((struct sockaddr_in*)i->ifa_netmask)->sin_addr.s_addr;
    }
  }
  freeifaddrs(list);
  unsigned index = if_nametoindex("en0");
  bad |= !link || !loop || !loop6 || index != 4 || if_nametoindex("lo0") != 1;
  printf("interfaces: lo0 IPv4 %d IPv6 %d en0 %u addr %08x mask %08x\n",
         loop, loop6, index, ntohl(ip), ntohl(mask));
  int loop_iflists = loopback_iflist(3) | loopback_iflist(6);
  printf("loopback interface records: %s\n", loop_iflists ? "failed" : "ok");
  bad |= loop_iflists;

  const char* key = "net.link.generic.system.ifcount";
  int mib[6] = {0}, expected[] = {4, 18, 0, 1, 1}, count = 0;
  size_t len = sizeof count, n = 6;
  bad |= sysctlbyname(key, &count, &len, NULL, 0) || count != 4;
  bad |= sysctlnametomib(key, mib, &n) || n != 5 || memcmp(mib, expected, sizeof expected);
  int all[] = {4, 18, 0, 3, 0, 1};
  unsigned char data[360] = {};
  len = 0;
  bad |= sysctl(all, 6, NULL, &len, NULL, 0) || len != sizeof data;
  len = sizeof data;
  bad |= sysctl(all, 6, data, &len, NULL, 0) || len != sizeof data ||
         memcmp(data, "lo0", 4) || memcmp(data + 180, "en0", 4);
  int route[] = {CTL_NET, PF_ROUTE, 0, AF_INET, 2, 2};
  len = sizeof data;
  bad |= sysctl(route, 6, data, &len, NULL, 0) || (len && (len != 140 || data[4] != index));
  if (len == 140) printf("default gateway %u.%u.%u.%u\n", data[112], data[113], data[114], data[115]);

  const size_t gateway_len = len;
  uint8_t dump[512];
  route[4] = 1;  // NET_RT_DUMP includes directly attached defaults
  route[5] = 0;
  len = sizeof dump;
  int dump_error = sysctl(route, 6, dump, &len, NULL, 0);
  uint16_t default_len = 0;
  bad |= dump_error != 0;
  if (!dump_error && len >= 92 && dump[4] == index) memcpy(&default_len, dump, sizeof default_len);
  if (gateway_len) {
    bad |= default_len != 140 || !(dump[8] & 2) || dump[109] != AF_INET;
  } else if (default_len) {
    bad |= default_len != 144 || (dump[8] & 2) || dump[109] != AF_LINK || dump[110] != index;
    printf("direct default link %u\n", dump[110]);
  }
  int loop_routes = loopback_route_dump(AF_UNSPEC, 1, 0, 7) |
                    loopback_route_dump(AF_INET, 7, 0, 3) |
                    loopback_route_dump(AF_INET6, 7, 0, 4) |
                    loopback_route_dump(AF_UNSPEC, 2, 0x200000, 6) |
                    loopback_route_dump(AF_UNSPEC, 2, 2, 0);
  printf("loopback route dump: %s\n", loop_routes ? "failed" : "ok");
  bad |= loop_routes;

  int fd = socket(AF_INET, SOCK_DGRAM, 0);
  if (fd < 0) return 1;
  struct __attribute__((packed)) { int32_t size; void* buf; } conf = {47, data};
  memset(data, 0xaa, sizeof data);
  bad |= ioctl(fd, 0xc00c6924ul, &conf) || conf.size != 32 || memcmp(data, "lo0", 4) || data[32] != 0xaa;
  conf.size = sizeof data;
  bad |= ioctl(fd, 0xc00c6924ul, &conf) || conf.size != (ip ? 64 : 32);
  if (ip) bad |= memcmp(data + 32, "en0", 4) || memcmp(data + 52, &ip, sizeof ip);
  memset(data, 0, sizeof data);
  memcpy(data, "en0", 3);
  bad |= ioctl(fd, 0xc02c6938ul, data) || data[16] != 0x20;
  if (mask) bad |= ioctl(fd, 0xc0206925ul, data) || memcmp(data + 20, &mask, 4);
  bad |= ioctl(fd, 0xc0206922ul, data) != -1 || errno != EADDRNOTAVAIL;
  bad |= ioctl(fd, 0xc0206950ul, data) || ioctl(fd, 0xc080696eul, data);
  bad |= ioctl(fd, 0xc030694cul, data) || data[16] != (1500 & 255) || data[44] != 64;
  close(fd);
  printf("interface queries: %s\n", bad ? "failed" : "ok");
  return bad;
}

static int localhost_route(int fd, int family, int include_interface) {
  enum { header = 92, link_len = 20 };
  uint8_t request[header + 28 + link_len] = {0, 0, 5, 4};  // RTM_VERSION, RTM_GET
  uint8_t reply[header + 3 * 28 + link_len] = {};
  struct sockaddr_in ipv4 = {.sin_len = sizeof ipv4, .sin_family = AF_INET};
  struct sockaddr_in6 ipv6 = {.sin6_len = sizeof ipv6, .sin6_family = AF_INET6};
  ipv4.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  ipv6.sin6_addr = in6addr_loopback;
  const void* address = family == AF_INET ? (const void*)&ipv4 : (const void*)&ipv6;
  const size_t address_len = family == AF_INET ? sizeof ipv4 : sizeof ipv6;
  uint16_t request_len = header + address_len + (include_interface ? link_len : 0);
  uint32_t requested = 0x01 | (include_interface ? 0x10 : 0);  // RTA_DST, RTA_IFP
  const int32_t sequence = 72;
  memcpy(request, &request_len, sizeof request_len);
  memcpy(request + 12, &requested, sizeof requested);
  memcpy(request + 20, &sequence, sizeof sequence);
  memcpy(request + header, address, address_len);
  if (include_interface) {
    request[header + address_len] = link_len;
    request[header + address_len + 1] = AF_LINK;
  }
  struct pollfd ready = {.fd = fd, .events = POLLIN};
  if (write(fd, request, request_len) != request_len || poll(&ready, 1, 3000) != 1) return 1;

  size_t expected = header + 2 * address_len + (include_interface ? link_len + address_len : 0);
  uint16_t reply_len, index;
  uint32_t flags, addresses, mtu;
  int32_t reply_sequence, error;
  if (read(fd, reply, sizeof reply) != (ssize_t)expected) return 1;
  memcpy(&reply_len, reply, sizeof reply_len);
  memcpy(&index, reply + 4, sizeof index);
  memcpy(&flags, reply + 8, sizeof flags);
  memcpy(&addresses, reply + 12, sizeof addresses);
  memcpy(&reply_sequence, reply + 20, sizeof reply_sequence);
  memcpy(&error, reply + 24, sizeof error);
  memcpy(&mtu, reply + 40, sizeof mtu);
  if (reply_len != expected || reply[2] != 5 || reply[3] != 4 || index != 1 ||
      (flags & 0x200045) != 0x200045 || addresses != (include_interface ? 0x33 : 0x03) ||
      reply_sequence != sequence || error || mtu != 16384 ||
      memcmp(reply + header, address, address_len) ||
      memcmp(reply + header + address_len, address, address_len)) return 1;
  if (!include_interface) return 0;
  const uint8_t* link = reply + header + 2 * address_len;
  return link[0] != link_len || link[1] != AF_LINK || link[4] != 24 || link[5] != 3 ||
         memcmp(link + 8, "lo0", 3) || memcmp(link + link_len, address, address_len);
}

// A route reply follows the socket through dup and fork, including after the
// original descriptor closes. A timeout bounds the test if there is no reply.
static int routing_socket(void) {
  int orig = socket(PF_ROUTE, SOCK_RAW, 0);
  if (orig < 0) { perror("PF_ROUTE"); return 1; }
  int type = -1;
  socklen_t type_len = sizeof type;
  int bad = getsockopt(orig, SOL_SOCKET, SO_TYPE, &type, &type_len) != 0 ||
            type_len != sizeof type || type != SOCK_RAW;
  if (bad) printf("routing socket SO_TYPE: %d\n", type);
  // Reuse a closed kqueue's number. Fork must not close the replacement.
  int fd = kqueue();
  if (fd < 0 || close(fd) || dup2(orig, fd) != fd) { close(orig); return 1; }
  close(orig);
  uint8_t query[92] = {92, 0, 5, 4};
  if (write(fd, query, 1) != -1 || errno != EINVAL) { close(fd); return 1; }
  pid_t child = fork();
  if (child < 0) { close(fd); return 1; }
  if (!child) _exit(write(fd, query, sizeof query) == sizeof query ? 0 : 1);
  int status = 0;
  struct pollfd ready = {.fd = fd, .events = POLLIN};
  bad |= waitpid(child, &status, 0) != child || status || poll(&ready, 1, 3000) != 1 ||
         read(fd, query, sizeof query) != sizeof query || !(query[8] & 0x40) ||
         memcmp(query + 16, &child, sizeof child);
  for (int include_interface = 0; include_interface <= 1; ++include_interface) {
    bad |= localhost_route(fd, AF_INET, include_interface);
    bad |= localhost_route(fd, AF_INET6, include_interface);
  }
  // A full acknowledgement queue must fail instead of silently dropping a reply.
  int i = 0;
  while (i < 8192 && write(fd, query, sizeof query) == sizeof query) ++i;
  bad |= i == 8192 || (errno != EAGAIN && errno != ENOBUFS);
  close(fd);
  printf("routing socket: %s\n", bad ? "failed" : "ok");
  return bad;
}

// so_cinforeq64 in Darwin's sys/socket_private.h.
struct ConnInfo {
  uint32_t cid, flags, index;
  int32_t error;
  void* src;
  uint32_t src_len, pad;
  void* dst;
  uint32_t dst_len, aux_type;
  void* aux;
  uint32_t aux_len, pad2;
};

// A bound TCP port without a listener reliably refuses the connection.
static int refused(void) {
  int server = socket(AF_INET, SOCK_STREAM, 0), fd = socket(AF_INET, SOCK_STREAM, 0);
  struct sockaddr_in addr = {.sin_len = sizeof addr, .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
  socklen_t size = sizeof addr;
  struct pollfd ready = {fd, POLLOUT, 0};
  struct ConnInfo info = {};
  // Queue lengths and TCP statistics are observations, not a read of SO_ERROR.
  int error = 0, queued = 0;
  uint8_t state;
  socklen_t len = sizeof error, bytes = sizeof queued, n = sizeof state;
  int bad = server < 0 || fd < 0 || bind(server, (struct sockaddr*)&addr, size) ||
            getsockname(server, (struct sockaddr*)&addr, &size) || fcntl(fd, F_SETFL, O_NONBLOCK) ||
            connect(fd, (struct sockaddr*)&addr, size) != -1 || errno != EINPROGRESS ||
            poll(&ready, 1, 3000) != 1 || ioctl(fd, 0xc0407398ul, &info) != -1 ||
            getsockopt(fd, SOL_SOCKET, SO_NREAD, &queued, &bytes) ||
            getsockopt(fd, IPPROTO_TCP, TCP_CONNECTION_INFO, &state, &n) ||
            getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &len) || error != ECONNREFUSED ||
            getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &len) || error;
  if (server >= 0) close(server);
  if (fd >= 0) close(fd);
  printf("pending connection error: %s\n", bad ? "failed" : "ok");
  return bad;
}

static int datagram(struct sockaddr* addr);
static int socket_pair_type(int expected) {
  int pair[2];
  if (socketpair(AF_UNIX, expected, 0, pair) != 0) { perror("socketpair"); return 1; }
  int type = -1;
  socklen_t len = sizeof type;
  int bad = getsockopt(pair[0], SOL_SOCKET, SO_TYPE, &type, &len) != 0 ||
            len != sizeof type || type != expected;
  close(pair[0]);
  close(pair[1]);
  printf("socketpair type %d: %s (type %d)\n", expected, bad ? "failed" : "ok", type);
  return bad;
}

// QUIC finds the path MTU by what IP_DONTFRAG refuses: a datagram that would be fragmented is
// EMSGSIZE. 65500 bytes are over the loopback's MTU with IPv6's headers only, whose datagrams may
// be larger than 65535 bytes; without the option they are sent.
static int dontfrag(void) {
  static char data[65500];
  struct sockaddr_in v4 = {.sin_len = sizeof v4, .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
  struct sockaddr_in6 v6 = {.sin6_len = sizeof v6, .sin6_family = AF_INET6, .sin6_addr = IN6ADDR_LOOPBACK_INIT};
  int bad = 0;
  for (int six = 0; six < 2; six++) {
    struct sockaddr* to = six ? (struct sockaddr*)&v6 : (struct sockaddr*)&v4;
    int level = six ? IPPROTO_IPV6 : IPPROTO_IP, name = six ? 62 : 28;  // IPV6_DONTFRAG, IP_DONTFRAG
    int on = 1, got = 0, size = 1 << 20;
    socklen_t len = sizeof got;
    int server = socket(to->sa_family, SOCK_DGRAM, 0), fd = socket(to->sa_family, SOCK_DGRAM, 0);
    socklen_t n = to->sa_len;
    int failed = server < 0 || fd < 0 || bind(server, to, n) || getsockname(server, to, &n) ||
                 setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &size, sizeof size) ||
                 sendto(fd, data, sizeof data, 0, to, n) != sizeof data ||
                 setsockopt(fd, level, name, &on, sizeof on) || getsockopt(fd, level, name, &got, &len) ||
                 got != 1 ||
                 (six && (sendto(fd, data, sizeof data, 0, to, n) != -1 || errno != EMSGSIZE)) ||
                 sendto(fd, data, 1200, 0, to, n) != 1200;
    printf("IPv%d don't fragment: %s\n", six ? 6 : 4, failed ? "failed" : "ok");
    bad |= failed;
    if (server >= 0) close(server);
    if (fd >= 0) close(fd);
  }
  return bad;
}

static int path_dns(void) {
  dispatch_semaphore_t sem = dispatch_semaphore_create(0);
  nw_path_monitor_t monitor = nw_path_monitor_create();
  if (!monitor) return 1;
  __block int status = -1, has_ipv4 = -1, has_dns = -1;
  nw_path_monitor_set_queue(monitor, dispatch_get_global_queue(0, 0));
  nw_path_monitor_set_update_handler(monitor, ^(nw_path_t path) {
    if (status >= 0) return;
    status = (int)nw_path_get_status(path);
    has_ipv4 = nw_path_has_ipv4(path) ? 1 : 0;
    has_dns = nw_path_has_dns(path) ? 1 : 0;
    dispatch_semaphore_signal(sem);
  });
  nw_path_monitor_start(monitor);
  long timed_out = dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC));
  nw_path_monitor_cancel(monitor);
  int satisfied = status == nw_path_status_satisfied;
  int bad = timed_out != 0 || status < 0 || has_ipv4 != satisfied || has_dns != satisfied;
  printf("nw_path: status=%d has_ipv4=%d has_dns=%d (%s)\n", status, has_ipv4, has_dns, bad ? "failed" : "ok");
  return bad;
}
static int sockopts_and_close_reuse(void);
static int listener(void);
static int through_dup(int edge);
static int evfilt_sock_through_dup(void);
static int http(int port);

static int loopback_reachability(const struct sockaddr* address) {
  const SCNetworkReachabilityFlags expected = kSCNetworkReachabilityFlagsReachable |
      kSCNetworkReachabilityFlagsIsLocalAddress | kSCNetworkReachabilityFlagsIsDirect;
  SCNetworkReachabilityRef target = SCNetworkReachabilityCreateWithAddress(NULL, address);
  SCNetworkReachabilityFlags flags = 0;
  int bad = !target || !SCNetworkReachabilityGetFlags(target, &flags) || (flags & expected) != expected;
  if (target) CFRelease(target);
  printf("Local reachability family %d: %s\n", address->sa_family, bad ? "failed" : "ok");
  return bad;
}

static int bound_interface(int family, int level, int option) {
  int fd = socket(family, SOCK_STREAM, 0);
  if (fd < 0) return 1;
  unsigned index = if_nametoindex("lo0");
  unsigned missing = 0x7fffffff;
  unsigned readback = 0, clear = 0;
  socklen_t n = sizeof readback;
  int bad = !index || setsockopt(fd, level, option, &index, sizeof index) ||
            setsockopt(fd, level, option, &missing, sizeof missing) != -1 || errno != ENXIO ||
            getsockopt(fd, level, option, &readback, &n) || n != sizeof readback || readback != index;
  n = sizeof readback;
  bad |= setsockopt(fd, level, option, &clear, sizeof clear) ||
         getsockopt(fd, level, option, &readback, &n) || n != sizeof readback || readback != 0;
  printf("Bound interface family %d: %s\n", family, bad ? "failed" : "ok");
  close(fd);
  return bad;
}

int main(int argc, char** argv) {
  enum { ipv6_bound_if = 125 };  // Darwin netinet6/in6.h
  struct sockaddr_in v4 = {.sin_len = sizeof v4, .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
  struct sockaddr_in6 v6 = {.sin6_len = sizeof v6, .sin6_family = AF_INET6, .sin6_addr = IN6ADDR_LOOPBACK_INIT};
  int bad = loopback_reachability((const struct sockaddr*)&v4) |
            loopback_reachability((const struct sockaddr*)&v6) |
            datagram((struct sockaddr*)&v4) | datagram((struct sockaddr*)&v6) | sockopts_and_close_reuse() |
            listener() | through_dup(0) | through_dup(1) | evfilt_sock_through_dup() | interfaces() |
            path_dns() | routing_socket() | refused() | socket_pair_type(SOCK_STREAM) |
            socket_pair_type(SOCK_DGRAM) | dontfrag() | bound_interface(AF_INET, IPPROTO_IP, IP_BOUND_IF) |
            bound_interface(AF_INET6, IPPROTO_IPV6, ipv6_bound_if);
  if (argc == 2) bad |= http(atoi(argv[1]));
  puts(bad ? "FAILED" : "done");
  return bad;
}

static int sockopts_and_close_reuse(void) {
  int fd = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
  if (fd < 0) return 1;
  // Dirty padding in Darwin struct timeval must not fail setsockopt(SO_RCVTIMEO) on Linux.
  struct timeval tv;
  memset(&tv, 0xaa, sizeof tv);
  tv.tv_sec = 1;
  tv.tv_usec = 250000;
  if (setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv) != 0) return 1;
  struct timeval got = {0, 0};
  socklen_t len = sizeof got;
  // (Linux keeps the timeout in ticks, rounded up: 252 ms at 250 Hz.)
  if (getsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &got, &len) != 0 || len != sizeof got ||
      got.tv_sec != 1 || got.tv_usec < 250000 || got.tv_usec >= 260000) return 1;
  int nosig = -1;
  len = sizeof nosig;
  if (getsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &nosig, &len) != 0 || nosig != 0) return 1;
  nosig = 1;
  if (setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &nosig, sizeof nosig) != 0 ||
      getsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &nosig, &len) != 0 || nosig != 1) return 1;
  nosig = 0;
  if (setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &nosig, sizeof nosig) != 0 ||
      getsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &nosig, &len) != 0 || nosig != 0) return 1;
  // Darwin SO_LINGER uses 1/100 s ticks; SO_LINGER_SEC uses seconds directly.
  struct linger lg = {.l_onoff = 1, .l_linger = 200};
  if (setsockopt(fd, SOL_SOCKET, SO_LINGER, &lg, sizeof lg) != 0) return 1;
  struct linger lg_out = {0, 0};
  len = sizeof lg_out;
  if (getsockopt(fd, SOL_SOCKET, SO_LINGER, &lg_out, &len) != 0 || len != sizeof lg_out ||
      !lg_out.l_onoff || lg_out.l_linger != 200) return 1;
  len = sizeof lg_out;
  if (getsockopt(fd, SOL_SOCKET, SO_LINGER_SEC, &lg_out, &len) != 0 || len != sizeof lg_out ||
      !lg_out.l_onoff || lg_out.l_linger != 2) return 1;
  lg = (struct linger){.l_onoff = 0, .l_linger = 0};
  if (setsockopt(fd, SOL_SOCKET, SO_LINGER_SEC, &lg, sizeof lg) != 0) return 1;
  // SO_NREAD / SO_NWRITE query socket queue counts via ioctl.
  int qbytes = -1;
  len = sizeof qbytes;
  if (getsockopt(fd, SOL_SOCKET, SO_NREAD, &qbytes, &len) != 0 || qbytes != 0) return 1;
  qbytes = -1;
  len = sizeof qbytes;
  if (getsockopt(fd, SOL_SOCKET, SO_NWRITE, &qbytes, &len) != 0 || qbytes != 0) return 1;
  // NECP client UUID returns a 16-byte uuid_t.
  unsigned char uuid[16];
  memset(uuid, 0x55, sizeof uuid);
  len = sizeof uuid;
  if (getsockopt(fd, SOL_SOCKET, 0x1111, uuid, &len) != 0 || len != sizeof uuid) return 1;
  for (size_t i = 0; i < sizeof uuid; ++i) if (uuid[i] != 0) return 1;
  // Closing an fd with a registered knote must drop it so a reused fd never fires the old knote.
  int kq = kqueue();
  if (kq < 0) return 1;
  struct kevent64_s ev = {.ident = (uint64_t)fd, .filter = EVFILT_WRITE, .flags = EV_ADD, .udata = 0xdeadbeef};
  if (kevent64(kq, &ev, 1, NULL, 0, 0, NULL) != 0) return 1;
  close(fd);
  if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &nosig, &len) == 0 || errno != EBADF) return 1;
  int reused = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
  if (reused < 0) return 1;
  struct timespec zero = {0, 50000000};
  int n = kevent64(kq, NULL, 0, &ev, 1, 0, &zero);
  close(reused);
  close(kq);
  if (n != 0) return 1;
  return 0;
}

// A listening socket takes a connection from this device: readable once one waits, and the
// connection has the listener's O_NONBLOCK and the peer's address in Darwin's layout.
static int listener(void) {
  int ls = socket(AF_INET, SOCK_STREAM, 0);
  struct sockaddr_in addr = {.sin_len = sizeof addr, .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_ANY)};
  socklen_t size = sizeof addr;
  if (ls < 0 || fcntl(ls, F_SETFL, O_NONBLOCK) || bind(ls, (struct sockaddr*)&addr, size) || listen(ls, 4) ||
      getsockname(ls, (struct sockaddr*)&addr, &size)) { perror("listen"); return 1; }
  struct sockaddr_storage from;
  socklen_t len = sizeof from;
  if (accept(ls, (struct sockaddr*)&from, &len) != -1 || errno != EWOULDBLOCK) { perror("accept, nothing waiting"); return 1; }
  int kq = kqueue();
  struct kevent64_s ev = {.ident = ls, .filter = EVFILT_READ, .flags = EV_ADD | EV_ONESHOT};
  struct timespec none = {0, 50000000}, wait = {3, 0};
  if (kevent64(kq, &ev, 1, &ev, 1, 0, &none) != 0) { printf("TCP listen: readable with nothing waiting\n"); return 1; }
  int c = socket(AF_INET, SOCK_STREAM, 0);
  addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  if (c < 0 || connect(c, (struct sockaddr*)&addr, sizeof addr)) { perror("connect"); return 1; }
  if (kevent64(kq, NULL, 0, &ev, 1, 0, &wait) != 1 || ev.filter != EVFILT_READ || ev.data < 1) {
    printf("TCP listen: not readable with a connection waiting\n");
    return 1;
  }
  len = sizeof from;
  int s = accept(ls, (struct sockaddr*)&from, &len);
  struct sockaddr_in* peer = (struct sockaddr_in*)&from;
  if (s < 0 || len != sizeof *peer || peer->sin_len != sizeof *peer || peer->sin_family != AF_INET ||
      peer->sin_addr.s_addr != htonl(INADDR_LOOPBACK) || !(fcntl(s, F_GETFL) & O_NONBLOCK)) {
    printf("TCP listen: accept %d len %u family %u\n", s, len, peer->sin_family);
    return 1;
  }
  char buf[8];
  struct pollfd p = {s, POLLIN, 0};
  int bad = write(c, "ping", 4) != 4 || poll(&p, 1, 2000) != 1 || read(s, buf, sizeof buf) != 4 || memcmp(buf, "ping", 4);
  unsigned out_if = 0;
  socklen_t out_if_len = sizeof out_if;
  unsigned loop = if_nametoindex("lo0");
  bad |= !loop || getsockopt(c, IPPROTO_IP, ip_out_if, &out_if, &out_if_len) ||
         out_if_len != sizeof out_if || out_if != loop;
  out_if_len = sizeof out_if;
  bad |= getsockopt(s, IPPROTO_IP, ip_out_if, &out_if, &out_if_len) ||
         out_if_len != sizeof out_if || out_if != loop;
  struct sockaddr_in dst;
  struct ConnInfo info = {.dst = &dst, .dst_len = sizeof dst};
  bad |= ioctl(c, 0xc0407398ul, &info) || info.index != 1 || info.error || !(info.flags & 2) ||
         info.src_len != sizeof dst || info.dst_len != sizeof dst || dst.sin_family != AF_INET ||
         dst.sin_port != addr.sin_port || dst.sin_addr.s_addr != addr.sin_addr.s_addr;
  // An accepted socket has no local connect. A reset while the dispatch
  // filter is disabled must still be delivered when the guest enables it.
  enum { sock_filter = -13, connected = 0x800, disconnected = 0x1000 };
  struct kevent64_s watch = {.ident = s, .filter = sock_filter, .flags = EV_ADD | EV_DISPATCH,
                             .fflags = connected | disconnected};
  bad |= kevent64(kq, &watch, 1, &ev, 1, 0, &wait) != 1 || ev.filter != sock_filter || ev.fflags != connected;
  struct linger reset = {.l_onoff = 1, .l_linger = 0};
  bad |= setsockopt(c, SOL_SOCKET, SO_LINGER, &reset, sizeof reset) != 0;
  close(c);
  bad |= poll(&p, 1, 2000) != 1;
  watch.flags = EV_ENABLE;
  bad |= kevent64(kq, &watch, 1, &ev, 1, 0, &wait) != 1 || ev.filter != sock_filter || ev.fflags != disconnected;
  printf("TCP listen: %s\n", bad ? "failed" : "ok");
  close(s);
  close(ls);
  close(kq);
  return bad;
}

// A stream socket connected or put to listen through a duplicate descriptor wakes the read
// and write filters registered on the original one: the unconnected state is the socket's,
// not the fd's. Until then both stay quiet, as XNU's do.
static int through_dup(int edge) {
  struct sockaddr_in addr = {.sin_len = sizeof addr, .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
  socklen_t size = sizeof addr;
  struct timespec none = {0, 50000000}, wait = {3, 0};
  struct kevent64_s ev, cev[2];
  int kq = kqueue(), ls = socket(AF_INET, SOCK_STREAM, 0), ls2 = -1;
  int c = -1, c2 = -1, s = -1, seen = 0, bad = 1;
  if (edge) {
    fileport_t port;
    if (ls < 0 || fileport_makeport(ls, &port)) { perror("TCP through dup: fileport"); goto out; }
    ls2 = fileport_makefd(port);
    mach_port_deallocate(mach_task_self(), port);
  } else if (ls >= 0) {
    ls2 = dup(ls);
  }
  if (kq < 0 || ls2 < 0 || fcntl(ls, F_SETFL, O_NONBLOCK) || bind(ls, (struct sockaddr*)&addr, size) ||
      getsockname(ls, (struct sockaddr*)&addr, &size)) { perror("TCP through dup: setup"); goto out; }
  ev = (struct kevent64_s){.ident = (uint64_t)ls, .filter = EVFILT_READ, .flags = EV_ADD | EV_ONESHOT};
  if (kevent64(kq, &ev, 1, &ev, 1, 0, &none) != 0) { printf("TCP through dup: unconnected listener readable\n"); goto out; }
  c = socket(AF_INET, SOCK_STREAM, 0);
  c2 = c >= 0 ? dup(c) : -1;
  if (c2 < 0) { perror("TCP through dup: dup"); goto out; }
  if (edge) {
    // Watch a duplicate, close the original, and connect via another alias.
    close(c);
    c = fcntl(c2, F_DUPFD, 32);
    if (c < 0) { perror("TCP through dup: F_DUPFD"); goto out; }
  }
  cev[0] = (struct kevent64_s){.ident = (uint64_t)c, .filter = EVFILT_READ, .flags = EV_ADD | (edge ? EV_CLEAR : 0)};
  cev[1] = (struct kevent64_s){.ident = (uint64_t)c, .filter = EVFILT_WRITE, .flags = EV_ADD | (edge ? EV_CLEAR : EV_ONESHOT)};
  if (kevent64(kq, cev, 2, cev, 2, 0, &none) != 0) { printf("TCP through dup: unconnected client ready\n"); goto out; }
  if (listen(ls2, 4) || connect(c2, (struct sockaddr*)&addr, sizeof addr)) { perror("TCP through dup: connect"); goto out; }
  // The listener readable and the client writable, in either order; each fires once.
  for (int i = 0; i < 2 && kevent64(kq, NULL, 0, &ev, 1, 0, &wait) == 1; ++i) {
    if (ev.flags & (EV_ERROR | EV_EOF)) goto out;
    if (ev.ident == (uint64_t)ls && ev.filter == EVFILT_READ) seen |= 1;
    else if (ev.ident == (uint64_t)c && ev.filter == EVFILT_WRITE) seen |= 2;
  }
  if (seen != 3) { printf("TCP through dup: after connect, ready %d of 3\n", seen); goto out; }
  if (edge && kevent64(kq, NULL, 0, &ev, 1, 0, &none) != 0) { printf("TCP through dup: replayed write\n"); goto out; }
  if ((s = accept(ls, NULL, NULL)) < 0 || write(s, "x", 1) != 1) { perror("TCP through dup: accept"); goto out; }
  if (kevent64(kq, NULL, 0, &ev, 1, 0, &wait) != 1 || ev.ident != (uint64_t)c || ev.filter != EVFILT_READ ||
      (ev.flags & (EV_ERROR | EV_EOF)) || ev.data != 1) { printf("TCP through dup: client not readable\n"); goto out; }
  bad = 0;
out:
  printf("TCP through dup%s: %s\n", edge ? " (EV_CLEAR)" : "", bad ? "failed" : "ok");
  if (s >= 0) close(s);
  if (c2 >= 0) close(c2);
  if (c >= 0) close(c);
  if (ls2 >= 0) close(ls2);
  if (ls >= 0) close(ls);
  if (kq >= 0) close(kq);
  return bad;
}

// EVFILT_SOCK must stay armed across dup / F_DUPFD_CLOEXEC after connect() (including
// descriptors >= 1024 and non-TCP Unix socketpairs), while listening sockets, unconnected
// PF_SYSTEM control sockets, and unconnected streams reusing a released fileport
// descriptor must stay quiet.
static int evfilt_sock_through_dup(void) {
  enum { sock_filter = -13, connected = 0x800, disconnected = 0x1000 };
  struct sockaddr_in addr = {.sin_len = sizeof addr, .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
  socklen_t size = sizeof addr;
  struct timespec none = {0, 50000000}, wait = {3, 0};
  struct kevent64_s ev;
  int kq = kqueue(), ls = socket(AF_INET, SOCK_STREAM, 0), ctl = socket(32 /*PF_SYSTEM*/, SOCK_DGRAM, 2 /*SYSPROTO_CONTROL*/);
  int c = -1, c_lo = -1, c_hi = -1, s = -1, u = -1, u2 = -1, sp[2] = {-1, -1}, sp_hi = -1, bad = 1;
  if (kq < 0 || ls < 0 || ctl < 0 || bind(ls, (struct sockaddr*)&addr, size) || listen(ls, 4) ||
      getsockname(ls, (struct sockaddr*)&addr, &size)) {
    perror("EVFILT_SOCK dup: setup");
    goto out;
  }
  ev = (struct kevent64_s){.ident = (uint64_t)ls, .filter = sock_filter, .flags = EV_ADD | EV_ONESHOT,
                           .fflags = connected};
  if (kevent64(kq, &ev, 1, &ev, 1, 0, &none) != 0) {
    printf("EVFILT_SOCK dup: listening socket reported NOTE_CONNECTED\n");
    goto out;
  }
  ev = (struct kevent64_s){.ident = (uint64_t)ctl, .filter = sock_filter, .flags = EV_ADD | EV_ONESHOT,
                           .fflags = connected};
  if (kevent64(kq, &ev, 1, &ev, 1, 0, &none) != 0) {
    printf("EVFILT_SOCK dup: unconnected PF_SYSTEM control socket reported NOTE_CONNECTED\n");
    goto out;
  }
  c = socket(AF_INET, SOCK_STREAM, 0);
  if (c < 0 || fcntl(c, F_SETFL, O_NONBLOCK)) { perror("EVFILT_SOCK dup: socket"); goto out; }
  if (connect(c, (struct sockaddr*)&addr, sizeof addr) != 0 && errno != EINPROGRESS) {
    perror("EVFILT_SOCK dup: connect");
    goto out;
  }
  c_lo = dup(c);
  c_hi = fcntl(c, F_DUPFD_CLOEXEC, 1050);
  close(c);
  c = -1;
  if (c_lo < 0 || c_hi < 1050) { perror("EVFILT_SOCK dup: dup/F_DUPFD_CLOEXEC"); goto out; }
  struct kevent64_s regs[2] = {
      {.ident = (uint64_t)c_lo, .filter = sock_filter, .flags = EV_ADD | EV_ONESHOT, .fflags = connected | disconnected},
      {.ident = (uint64_t)c_hi, .filter = sock_filter, .flags = EV_ADD | EV_ONESHOT, .fflags = connected | disconnected},
  };
  if (kevent64(kq, regs, 2, NULL, 0, 0, NULL) != 0) { perror("EVFILT_SOCK dup: register"); goto out; }
  int seen = 0;
  for (int i = 0; i < 2 && kevent64(kq, NULL, 0, &ev, 1, 0, &wait) == 1; ++i) {
    if (ev.filter != sock_filter || !(ev.fflags & connected)) goto out;
    if (ev.ident == (uint64_t)c_lo) seen |= 1;
    else if (ev.ident == (uint64_t)c_hi) seen |= 2;
  }
  if (seen != 3) { printf("EVFILT_SOCK dup: ready %d of 3 (lo=%d hi=%d)\n", seen, c_lo, c_hi); goto out; }
  s = accept(ls, NULL, NULL);
  // Connected AF_UNIX SOCK_STREAM socketpair duplicated above 1024 must report connect and disconnect.
  if (socketpair(AF_UNIX, SOCK_STREAM, 0, sp) != 0) { perror("EVFILT_SOCK dup: socketpair"); goto out; }
  sp_hi = fcntl(sp[0], F_DUPFD_CLOEXEC, 1050);
  if (sp_hi < 1050) { perror("EVFILT_SOCK dup: unix F_DUPFD_CLOEXEC"); goto out; }
  ev = (struct kevent64_s){.ident = (uint64_t)sp_hi, .filter = sock_filter,
                           .flags = EV_ADD | EV_CLEAR | EV_DISPATCH, .fflags = connected | disconnected};
  if (kevent64(kq, &ev, 1, &ev, 1, 0, &wait) != 1 || ev.filter != sock_filter || !(ev.fflags & connected)) {
    printf("EVFILT_SOCK dup: high unix socketpair missed NOTE_CONNECTED (fd=%d)\n", sp_hi);
    goto out;
  }
  ev = (struct kevent64_s){.ident = (uint64_t)sp_hi, .filter = sock_filter,
                           .flags = EV_ADD | EV_ENABLE | EV_CLEAR | EV_DISPATCH, .fflags = disconnected};
  if (kevent64(kq, &ev, 1, NULL, 0, 0, NULL) != 0) { perror("EVFILT_SOCK dup: unix re-arm"); goto out; }
  close(sp[1]);
  sp[1] = -1;
  if (kevent64(kq, NULL, 0, &ev, 1, 0, &wait) != 1 || ev.filter != sock_filter || !(ev.fflags & disconnected)) {
    printf("EVFILT_SOCK dup: high unix socketpair missed NOTE_DISCONNECTED (fd=%d)\n", sp_hi);
    goto out;
  }
  // Release a connected socket's fileport, then reuse its private descriptor for an unconnected stream.
  fileport_t fp = MACH_PORT_NULL;
  if (fileport_makeport(c_lo, &fp)) { perror("EVFILT_SOCK dup: fileport connected"); goto out; }
  mach_port_deallocate(mach_task_self(), fp);
  u = socket(AF_INET, SOCK_STREAM, 0);
  if (u < 0 || fileport_makeport(u, &fp)) { perror("EVFILT_SOCK dup: fileport unconnected"); goto out; }
  u2 = fileport_makefd(fp);
  mach_port_deallocate(mach_task_self(), fp);
  if (u2 < 0) { perror("EVFILT_SOCK dup: fileport_makefd"); goto out; }
  ev = (struct kevent64_s){.ident = (uint64_t)u2, .filter = sock_filter, .flags = EV_ADD | EV_ONESHOT,
                           .fflags = connected | disconnected};
  if (kevent64(kq, &ev, 1, &ev, 1, 0, &none) != 0) {
    printf("EVFILT_SOCK dup: unconnected stream via reused fileport fired fflags=%#x\n", ev.fflags);
    goto out;
  }
  bad = 0;
out:
  printf("EVFILT_SOCK through dup: %s\n", bad ? "failed" : "ok");
  if (sp_hi >= 0) close(sp_hi);
  if (sp[1] >= 0) close(sp[1]);
  if (sp[0] >= 0) close(sp[0]);
  if (u2 >= 0) close(u2);
  if (u >= 0) close(u);
  if (s >= 0) close(s);
  if (c_hi >= 0) close(c_hi);
  if (c_lo >= 0) close(c_lo);
  if (c >= 0) close(c);
  if (ctl >= 0) close(ctl);
  if (ls >= 0) close(ls);
  if (kq >= 0) close(kq);
  return bad;
}

static int datagram(struct sockaddr* addr) {
  int fd = socket(addr->sa_family, SOCK_DGRAM, IPPROTO_UDP);
  socklen_t size = addr->sa_len;
  if (fd < 0 || bind(fd, addr, size) || getsockname(fd, addr, &size)) { perror("bind"); return 1; }
  if (addr->sa_family == AF_INET) {
    int index = -1, tos = 0x20, actual = 0;
    socklen_t n = sizeof index;
    if (getsockopt(fd, IPPROTO_IP, ip_out_if, &index, &n) || index ||
        setsockopt(fd, IPPROTO_IP, IP_TOS, &tos, sizeof tos) ||
        getsockopt(fd, IPPROTO_IP, IP_TOS, &actual, &n) || actual != tos) return 1;
  }
  char buf[16];
  struct sockaddr_storage from;
  socklen_t len = sizeof from;
  struct pollfd p = {fd, POLLIN, 0};
  int bad = sendto(fd, "ping", 4, 0, addr, size) != 4 || poll(&p, 1, 2000) != 1 ||
            recvfrom(fd, buf, sizeof buf, 0, (struct sockaddr*)&from, &len) != 4 ||
            memcmp(buf, "ping", 4) || len != size || memcmp(&from, addr, len);
  if (!bad && addr->sa_family == AF_INET) {
    const void* bad_ptrs[] = {(const void*)0x1000, (const void*)0x7fffff000000ULL};
    for (size_t i = 0; i < 2 && !bad; ++i) {
      errno = 0;
      if (recvfrom(fd, (void*)bad_ptrs[i], 4, MSG_DONTWAIT, NULL, NULL) != -1 || errno != EAGAIN) bad = 1;
      errno = 0;
      if (sendto(fd, bad_ptrs[i], 4, 0, addr, size) != -1 || errno != EFAULT) bad = 1;
      // Queue a datagram first so non-blocking recvfrom reaches copyout (XNU returns EAGAIN when empty).
      if (sendto(fd, "ping", 4, 0, addr, size) != 4 || poll(&p, 1, 2000) != 1) bad = 1;
      errno = 0;
      if (recvfrom(fd, (void*)bad_ptrs[i], 4, MSG_DONTWAIT, NULL, NULL) != -1 || errno != EFAULT) bad = 1;
      // Drain the queued packet if the failed recvfrom left it (MSG_PEEK isn't needed: EFAULT may consume or leave it).
      (void)recvfrom(fd, buf, sizeof buf, MSG_DONTWAIT, NULL, NULL);
    }
    if (!bad && fcntl(fd, F_SETFL, O_NONBLOCK) == 0) {
      for (size_t i = 0; i < 2 && !bad; ++i) {
        errno = 0;
        if (recvfrom(fd, (void*)bad_ptrs[i], 4, 0, NULL, NULL) != -1 || errno != EAGAIN) bad = 1;
        if (sendto(fd, "ping", 4, 0, addr, size) != 4 || poll(&p, 1, 2000) != 1) bad = 1;
        errno = 0;
        if (recvfrom(fd, (void*)bad_ptrs[i], 4, 0, NULL, NULL) != -1 || errno != EFAULT) bad = 1;
        (void)recvfrom(fd, buf, sizeof buf, 0, NULL, NULL);
      }
    } else if (!bad) {
      bad = 1;
    }
  }
  printf("UDP family %u: %s\n", addr->sa_family, bad ? "failed" : "ok");
  close(fd);
  return bad;
}

static int http(int port) {
  int fd = socket(AF_INET, SOCK_STREAM, 0);
  struct sockaddr_in addr = {.sin_len = sizeof addr, .sin_family = AF_INET, .sin_port = htons(port),
                             .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
  sa_endpoints_t ep = {.sae_dstaddr = (struct sockaddr*)&addr, .sae_dstaddrlen = sizeof addr};
  if (fd < 0 || fcntl(fd, F_SETFL, O_NONBLOCK)) return 1;
  // Network.framework registers the private EVFILT_SOCK before connecting.
  enum { sock_filter = -13, connected = 0x800, disconnected = 0x1000 };
  int kq = kqueue();
  struct kevent64_s ev = {.ident = fd, .filter = sock_filter, .flags = EV_ADD | EV_ONESHOT,
                          .fflags = connected | disconnected};
  if (kevent64(kq, &ev, 1, NULL, 0, 0, NULL)) return 1;
  if (connectx(fd, &ep, 0, 0, NULL, 0, NULL, NULL) && errno != EINPROGRESS) { perror("connectx"); return 1; }
  struct timespec timeout = {3, 0};
  struct kevent64_s read_event = {.ident = fd, .filter = EVFILT_READ, .flags = EV_ADD};
  if (kevent64(kq, &read_event, 1, &ev, 1, 0, &timeout) != 1 ||
      ev.filter != sock_filter || ev.fflags != connected) return 1;
  int error = -1;
  socklen_t len = sizeof error;
  struct pollfd p = {fd, POLLOUT, 0};
  if (poll(&p, 1, 3000) != 1 || getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &len) || error) return 1;
  int index = 0;
  if (getsockopt(fd, IPPROTO_IP, ip_out_if, &index, &len) || len != sizeof index || index != 4) return 1;
  const char request[] = "GET / HTTP/1.0\r\nHost: localhost\r\n\r\n";
  struct iovec parts[] = {{(void*)request, 4}, {(void*)(request + 4), sizeof request - 5}};
  struct msghdr msg = {.msg_iov = parts, .msg_iovlen = 2};
  if (sendmsg(fd, &msg, 0) != sizeof request - 1) return 1;
  char response[256] = {0};
  p.events = POLLIN;
  if (kevent64(kq, NULL, 0, &ev, 1, 0, &timeout) != 1 || ev.filter != EVFILT_READ) return 1;
  close(kq);
  size_t used = 0;
  while (used < 12) {
    if (poll(&p, 1, 3000) != 1) return 1;
    struct iovec dst = {response + used, sizeof response - 1 - used};
    struct msghdr reply = {.msg_iov = &dst, .msg_iovlen = 1};
    ssize_t n = recvmsg(fd, &reply, 0);
    if (n <= 0) return 1;
    used += n;
  }
  printf("HTTP: %.12s\n", response);
  close(fd);
  return strncmp(response, "HTTP/", 5) || strncmp(response + 9, "200", 3);
}
