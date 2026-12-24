// SPDX-License-Identifier: GPL-3.0-or-later
// Compare directory notifications on native macOS and a macOS guest.
// xcrun clang -arch arm64 -fblocks -framework CoreServices file-notify-probe.c -o file-notify-probe
// ./file-notify-probe DIRECTORY
// The probe creates and removes its own subdirectory inside DIRECTORY.
#include <CoreServices/CoreServices.h>
#include <dispatch/dispatch.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <unistd.h>

static atomic_uint fs_count;
static const char *scope;
static void event_handler(ConstFSEventStreamRef stream, void *info, size_t n,
                          void *paths, const FSEventStreamEventFlags flags[],
                          const FSEventStreamEventId ids[]) {
    const char *const *names = paths;
    size_t scope_length = strlen(scope);
    (void)stream;
    (void)info;
    (void)ids;
    for (size_t i = 0; i < n; ++i) {
        if (strncmp(names[i], scope, scope_length) == 0 && names[i][scope_length] == '/') {
            printf("FSEvents %s flags=0x%x\n", names[i] + scope_length + 1, flags[i]);
            atomic_fetch_add(&fs_count, 1);
        }
    }
}

int main(int argc, char **argv) {
    setlinebuf(stdout);
    if (argc != 2) return 1;
    char canonical[PATH_MAX], scratch[PATH_MAX];
    if (!realpath(argv[1], canonical)) { perror("realpath"); return 2; }
    int len = snprintf(scratch, sizeof(scratch), "%s/idroid-notify.XXXXXX", canonical);
    if (len < 0 || (size_t)len >= sizeof(scratch)) return 2;
    scope = mkdtemp(scratch);
    if (!scope) { perror("mkdtemp"); return 2; }
    int directory = open(scope, O_EVTONLY | O_DIRECTORY);
    int queue = kqueue();
    if (directory < 0 || queue < 0) {
        perror("open/kqueue");
        rmdir(scope);
        return 3;
    }

    struct kevent change;
    EV_SET(&change, directory, EVFILT_VNODE, EV_ADD | EV_CLEAR, NOTE_WRITE, 0, NULL);
    int registered = kevent(queue, &change, 1, NULL, 0, NULL);
    printf("vnode register=%d errno=%d\n", registered, registered < 0 ? errno : 0);
    CFStringRef path = CFStringCreateWithCString(NULL, scope, kCFStringEncodingUTF8);
    const void *entry = path;
    CFArrayRef paths = CFArrayCreate(NULL, &entry, 1, &kCFTypeArrayCallBacks);
    FSEventStreamRef stream = FSEventStreamCreate(NULL, event_handler, NULL, paths,
        kFSEventStreamEventIdSinceNow, 0.05, kFSEventStreamCreateFlagFileEvents | kFSEventStreamCreateFlagNoDefer);
    CFRelease(paths);
    CFRelease(path);
    bool started = false;
    if (stream) {
        FSEventStreamSetDispatchQueue(stream, dispatch_get_main_queue());
        started = FSEventStreamStart(stream);
    }
    printf("stream created=%d started=%d\n", stream != NULL, started);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0), ^{
        usleep(350000);
        int status = 0;
        for (int i = 0; i < 3; ++i) {
            int r;
            if (i == 0) {
                r = openat(directory, "probe-created.txt", O_CREAT | O_EXCL | O_WRONLY, 0600);
                if (r >= 0) close(r);
            } else if (i == 1) {
                r = renameat(directory, "probe-created.txt", directory, "probe-renamed.txt");
            } else {
                r = unlinkat(directory, "probe-renamed.txt", 0);
            }
            int mutation_errno = r < 0 ? errno : 0;
            if (mutation_errno) {
                printf("step=%d mutation_errno=%d\n", i, mutation_errno);
                status = 4;
                break;
            }
            struct timespec timeout = { .tv_sec = 1 };
            struct kevent event;
            int count = kevent(queue, NULL, 0, &event, 1, &timeout);
            printf("step=%d mutation_errno=%d vnode=%d write=%d\n", i, mutation_errno, count,
                   count == 1 && (event.fflags & NOTE_WRITE) != 0);
            usleep(450000);
        }
        printf("fsevents_total=%u\n", atomic_load(&fs_count));
        if (started) FSEventStreamStop(stream);
        if (stream) { FSEventStreamInvalidate(stream); FSEventStreamRelease(stream); }
        unlinkat(directory, "probe-created.txt", 0);
        unlinkat(directory, "probe-renamed.txt", 0);
        close(directory);
        close(queue);
        if (rmdir(scope) < 0 && !status) status = 5;
        exit(status);
    });
    dispatch_main();
}
