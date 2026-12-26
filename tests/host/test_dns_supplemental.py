# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise DNS publication for a bridged service without a macOS setup entry."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform == "darwin", "requires CoreFoundation")
class SupplementalDnsTest(unittest.TestCase):
    def test_registered_and_unregistered_services(self):
        root = Path(__file__).resolve().parents[2]
        source = (root / "guest/dns/idroid-dns.c").read_text()
        route_types = source[source.index("enum {\n  kNetRtDump"):
                             source.index("struct DnsServers {")]
        router = source[source.index("static struct in_addr default_router("):
                        source.index("// 1 for a complete lease")]
        publication = source[source.index("static CFArrayRef one_address("):
                             source.index("#if !defined(IDROID_DNS_MAC)")]
        verification = source[source.index("static int still_published("):
                              source.index("static void publish_service(void) {")]
        program = r"""
#include <CoreFoundation/CoreFoundation.h>
#include <arpa/inet.h>
#include <assert.h>
#include <stdio.h>
#include <string.h>
struct TestStore { bool setup; bool supplemental; CFDictionaryRef state; };
typedef struct TestStore* SCDynamicStoreRef;
#define SERVICE_KEY "State:/Network/Service/dev.idroid.en0/"
#define SERVICE_SETUP_KEY "Setup:/Network/Service/dev.idroid.en0/Interface"
""" + route_types + router + r"""
struct DnsServers { size_t count; struct in_addr addrs[2]; };

static CFPropertyListRef store_copy(SCDynamicStoreRef store, CFStringRef key) {
    if (CFEqual(key, CFSTR(SERVICE_SETUP_KEY)))
        return store->setup ? CFRetain(CFSTR("present")) : NULL;
    const void* value = store->state ? CFDictionaryGetValue(store->state, key) : NULL;
    return value ? CFRetain(value) : NULL;
}

static Boolean store_set(SCDynamicStoreRef store, CFDictionaryRef payload,
                         CFArrayRef remove, CFArrayRef notify) {
    (void)notify;
    if (store->state) {
        CFRelease(store->state);
        store->state = NULL;
    }
    if (remove) {
        assert(!payload && CFArrayGetCount(remove) == 2);
        assert(CFArrayContainsValue(remove, CFRangeMake(0, 2), CFSTR(SERVICE_KEY "IPv4")));
        assert(CFArrayContainsValue(remove, CFRangeMake(0, 2), CFSTR(SERVICE_KEY "DNS")));
        return true;
    }
    CFDictionaryRef dns = CFDictionaryGetValue(payload, CFSTR(SERVICE_KEY "DNS"));
    CFArrayRef servers = CFDictionaryGetValue(dns, CFSTR("ServerAddresses"));
    assert(CFArrayGetCount(servers) == 2);
    assert(CFEqual(CFArrayGetValueAtIndex(servers, 0), CFSTR("192.0.2.53")));
    assert(CFEqual(CFArrayGetValueAtIndex(servers, 1), CFSTR("127.0.0.1")));
    CFArrayRef domains = CFDictionaryGetValue(dns, CFSTR("SupplementalMatchDomains"));
    assert((domains != NULL) == store->supplemental);
    if (domains) {
        assert(CFArrayGetCount(domains) == 1);
        assert(CFEqual(CFArrayGetValueAtIndex(domains, 0), CFSTR("")));
    }
    store->state = CFRetain(payload);
    return true;
}

static int sc_error(void) { return 0; }
static const char* sc_error_string(int error) { (void)error; return ""; }
""" + publication + verification + r"""
static void check_default_router(void) {
    struct Lease lease = {{inet_addr("192.0.2.2")}, {inet_addr("255.255.255.0")}, {0}};
    struct {
        struct RouteMessage msg;
        struct sockaddr_in dest, gateway, mask;
    } packet = {
        .msg = {.msglen = sizeof packet, .index = 4, .flags = kRtfUp | kRtfGateway, .addrs = 7},
        .dest = {.sin_len = sizeof(struct sockaddr_in), .sin_family = AF_INET},
        .gateway = {.sin_len = sizeof(struct sockaddr_in), .sin_family = AF_INET,
                    .sin_addr = {inet_addr("192.0.2.1")}},
        .mask = {.sin_len = sizeof(struct sockaddr_in), .sin_family = AF_INET},
    };
    const char* table = (const char*)&packet;
    assert(default_router(table, sizeof packet, 4, &lease).s_addr == inet_addr("192.0.2.1"));
    packet.msg.flags = kRtfUp;
    packet.gateway.sin_family = AF_LINK;
#ifdef IDROID_DNS_MAC
    assert(default_router(table, sizeof packet, 4, &lease).s_addr == lease.addr.s_addr);
#else
    assert(default_router(table, sizeof packet, 4, &lease).s_addr == 0);
#endif
    assert(default_router(table, sizeof packet, 2, &lease).s_addr == 0);
    assert(default_router(table, sizeof packet - 1, 4, &lease).s_addr == 0);
    packet.mask.sin_addr.s_addr = inet_addr("128.0.0.0");
    assert(default_router(table, sizeof packet, 4, &lease).s_addr == 0);
    packet.mask.sin_addr.s_addr = 0;
    lease.mask.s_addr = INADDR_BROADCAST;
    assert(default_router(table, sizeof packet, 4, &lease).s_addr == 0);
}

int main(void) {
    check_default_router();
    struct Lease lease = {{inet_addr("192.0.2.2")}, {inet_addr("255.255.255.0")}, {0}};
    struct DnsServers dns = {1, {{inet_addr("192.0.2.53")}}};
    struct TestStore store = {0};
    for (int setup = 0; setup <= 1; ++setup) {
        for (int router = 0; router <= 1; ++router) {
            store.setup = setup;
            lease.router.s_addr = router ? inet_addr("192.0.2.1") : 0;
            store.supplemental = !router;
#ifdef IDROID_DNS_MAC
            store.supplemental = store.supplemental || !setup;
#endif
            bool supplemental = needs_supplemental_dns(&store, &lease);
            assert(supplemental == store.supplemental);
            assert(publish(&store, &lease, &dns, supplemental));
            assert(still_published(&store, &dns, supplemental));
            if (!supplemental)
                assert(!still_published(&store, &dns, true));
            assert(publish(&store, NULL, &dns, false));
            assert(!still_published(&store, &dns, supplemental));
        }
    }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "dns-publication"
            for macros in ([], ["-DIDROID_DNS_MAC"]):
                with self.subTest(macros=macros):
                    subprocess.run(
                        ["cc", *macros, "-x", "c", "-", "-framework", "CoreFoundation",
                         "-o", exe], input=program, text=True, check=True,
                    )
                    subprocess.run([exe], check=True, timeout=5)
