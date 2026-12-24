// SPDX-License-Identifier: GPL-3.0-or-later
// Compare editor-style libdispatch vnode monitors on a Mac and the macOS guest.
// xcrun clang -Wall -Wextra -arch arm64 -fblocks mac-atomic-save-probe.c -o mac-atomic-save-probe
// ./mac-atomic-save-probe WRITABLE_DIRECTORY
#include <dispatch/dispatch.h>
#include <fcntl.h>
#include <limits.h>
#include <spawn.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;
static char scratch[PATH_MAX];
static char executable[PATH_MAX];
static int directory = -1;
static int original = -1;
static pid_t writer = -1;
static unsigned registered;
static bool saw_new_content, old_inode_changed;
static dispatch_source_t directory_source, original_source;

static const char kTarget[] = "example.c";
static const char kTemporary[] = "example.c.save";
static const char kOriginal[] = "int value = 1;\n";
static const char kReplacement[] = "int value = 2;\n";

static int create_file(int dir, const char *name, const char *body) {
  int out = openat(dir, name, O_WRONLY | O_CREAT | O_EXCL, 0600);
  if (out < 0) return -1;
  bool ok = write(out, body, strlen(body)) == (ssize_t)strlen(body);
  if (close(out) < 0) ok = false;
  return ok ? 0 : -1;
}

static int save(const char *path) {
  int fd = open(path, O_DIRECTORY | O_RDONLY);
  if (fd < 0) return 1;
  bool ok = create_file(fd, kTemporary, kReplacement) == 0 &&
            renameat(fd, kTemporary, fd, kTarget) == 0;
  close(fd);
  return ok ? 0 : 2;
}

static bool has_content(int fd, const char *want) {
  char data[128];
  ssize_t size = pread(fd, data, sizeof(data), 0);
  return size == (ssize_t)strlen(want) && memcmp(data, want, (size_t)size) == 0;
}

static void finish(void) {
  int status = -1;
  bool saved = writer > 0 && waitpid(writer, &status, 0) == writer &&
               WIFEXITED(status) && !WEXITSTATUS(status);
  int updated = openat(directory, kTarget, O_RDONLY);
  struct stat before, after;
  bool replaced = updated >= 0 && fstat(original, &before) == 0 && fstat(updated, &after) == 0 &&
                  before.st_ino != after.st_ino && has_content(original, kOriginal) &&
                  has_content(updated, kReplacement);
  printf("child-save=%d inode-replaced=%d directory-saw-saved-content=%d old-file-notified=%d\n",
         saved, replaced, saw_new_content, old_inode_changed);
  if (updated >= 0) close(updated);
  dispatch_source_cancel(directory_source);
  dispatch_source_cancel(original_source);
  unlinkat(directory, kTemporary, 0);
  unlinkat(directory, kTarget, 0);
  close(original);
  close(directory);
  rmdir(scratch);
  exit(saved && replaced && saw_new_content && old_inode_changed ? 0 : 2);
}

static void start_writer(void) {
  if (++registered != 2) return;
  char *args[] = {executable, "--save", scratch, NULL};
  if (posix_spawn(&writer, executable, NULL, NULL, args, environ) != 0) writer = -1;
}

int main(int argc, char **argv) {
  if (argc == 3 && strcmp(argv[1], "--save") == 0) return save(argv[2]);
  if (argc != 2 || !realpath(argv[0], executable)) return 1;
  char parent[PATH_MAX];
  if (!realpath(argv[1], parent)) return 1;
  int size = snprintf(scratch, sizeof(scratch), "%s/AtomicSave.XXXXXX", parent);
  if (size < 0 || (size_t)size >= sizeof(scratch) || !mkdtemp(scratch)) return 1;
  directory = open(scratch, O_RDONLY | O_DIRECTORY);
  if (directory < 0 || create_file(directory, kTarget, kOriginal) < 0) return 1;
  original = openat(directory, kTarget, O_RDONLY);
  if (original < 0) return 1;
  dispatch_queue_t queue = dispatch_get_main_queue();
  directory_source = dispatch_source_create(
      DISPATCH_SOURCE_TYPE_VNODE, (uintptr_t)directory, DISPATCH_VNODE_WRITE, queue);
  original_source = dispatch_source_create(
      DISPATCH_SOURCE_TYPE_VNODE, (uintptr_t)original, DISPATCH_VNODE_DELETE | DISPATCH_VNODE_RENAME, queue);
  dispatch_source_set_registration_handler(directory_source, ^{ start_writer(); });
  dispatch_source_set_registration_handler(original_source, ^{ start_writer(); });
  dispatch_source_set_event_handler(directory_source, ^{
    int current = openat(directory, kTarget, O_RDONLY);
    saw_new_content = saw_new_content || (current >= 0 && has_content(current, kReplacement));
    if (current >= 0) close(current);
    if (saw_new_content && old_inode_changed) finish();
  });
  dispatch_source_set_event_handler(original_source, ^{
    old_inode_changed = true;
    if (saw_new_content) finish();
  });
  dispatch_resume(directory_source);
  dispatch_resume(original_source);
  dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC), queue, ^{ finish(); });
  dispatch_main();
}
