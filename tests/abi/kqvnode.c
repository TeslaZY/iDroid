// SPDX-License-Identifier: GPL-3.0-or-later
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <sys/event.h>
#include <sys/stat.h>
#include <sys/wait.h>

#include "abi.h"

static int change(int queue, int fd, uint16_t flags, uint32_t notes) {
  struct kevent request;
  EV_SET(&request, fd, EVFILT_VNODE, flags, notes, 0, NULL);
  return kevent(queue, &request, 1, NULL, 0, NULL);
}

static void observed(const char *key, int queue, int fd) {
  struct timespec wait = {1, 0};
  struct kevent event;
  int n = kevent(queue, NULL, 0, &event, 1, &wait);
  if (n == 1)
    REC(key, "ident %d flags %#x notes %#x", event.ident == (uintptr_t)fd, event.flags, event.fflags);
  else
    REC(key, "count %d", n);
}

static void quiet(const char *key, int queue) {
  struct timespec wait = {0, 50000000};
  struct kevent event;
  REC(key, "count %d", kevent(queue, NULL, 0, &event, 1, &wait));
}

static int aliases(int directory, int first_queue) {
  int alias = dup(directory), second_queue = kqueue();
  int result = -1;
  if (alias < 0 || second_queue < 0) goto done;
  if (change(first_queue, directory, EV_ADD | EV_CLEAR, NOTE_WRITE)) goto done;
  int file = openat(directory, "alias-test", O_WRONLY | O_CREAT | O_EXCL, 0600);
  if (file < 0) goto done;
  close(file);
  if (change(second_queue, alias, EV_ADD | EV_CLEAR, NOTE_WRITE)) goto done;
  observed("first watch sees existing change", first_queue, directory);
  quiet("new watch does not replay changes", second_queue);

  pid_t writer = fork();
  if (writer == 0) _exit(unlinkat(directory, "alias-test", 0) != 0);
  int status;
  if (writer < 0 || waitpid(writer, &status, 0) != writer ||
      !WIFEXITED(status) || WEXITSTATUS(status))
    goto done;
  observed("first watch sees child change", first_queue, directory);
  observed("alias watch sees child change", second_queue, alias);

  if (change(first_queue, directory, EV_DELETE, 0)) goto done;
  file = openat(directory, "alias-test", O_WRONLY | O_CREAT | O_EXCL, 0600);
  if (file < 0) goto done;
  close(file);
  observed("alias keeps watching after first delete", second_queue, alias);
  quiet("deleted watch remains quiet", first_queue);
  result = 0;
done:
  if (second_queue >= 0) close(second_queue);
  if (alias >= 0) close(alias);
  unlinkat(directory, "alias-test", 0);
  return result;
}

int main(void) {
  char path[] = "/tmp/idroid-vnode.XXXXXX";
  if (!mkdtemp(path)) return 1;
  int dir = open(path, O_EVTONLY | O_DIRECTORY), queue = kqueue(), file = -1;
  if (dir < 0 || queue < 0) goto done;
  int rc = change(queue, INT32_MAX, EV_ADD, NOTE_WRITE);
  REC("invalid descriptor", "rc %d errno %d", rc, rc < 0 ? errno : 0);
  if (change(queue, dir, EV_ADD | EV_CLEAR, NOTE_WRITE)) goto done;
  if ((file = openat(dir, "before", O_RDWR | O_CREAT | O_EXCL, 0600)) < 0) goto done;
  observed("directory create", queue, dir);
  quiet("clear drained", queue);
  if (renameat(dir, "before", dir, "after")) goto done;
  observed("directory rename", queue, dir);
  if (change(queue, dir, EV_DELETE, 0)) goto done;

  const uint32_t notes = NOTE_WRITE | NOTE_EXTEND | NOTE_ATTRIB | NOTE_DELETE | NOTE_LINK | NOTE_RENAME;
  if (change(queue, file, EV_ADD | EV_CLEAR, notes) || write(file, "ab", 2) != 2) goto done;
  observed("file extend", queue, file);
  if (pwrite(file, "c", 1, 0) != 1) goto done;
  observed("file overwrite", queue, file);
  if (ftruncate(file, 1)) goto done;
  observed("file truncate", queue, file);
  if (fchmod(file, 0644)) goto done;
  observed("file chmod", queue, file);
  if (renameat(dir, "after", dir, "before")) goto done;
  observed("file rename", queue, file);
  if (change(queue, file, EV_DISABLE, 0) || write(file, "d", 1) != 1) goto done;
  quiet("file disabled", queue);
  if (change(queue, file, EV_ENABLE, notes)) goto done;
  quiet("zero interest while disabled", queue);
  if (change(queue, file, EV_DISABLE, notes) || write(file, "e", 1) != 1) goto done;
  quiet("pending suppressed", queue);
  if (change(queue, file, EV_ENABLE, notes)) goto done;
  observed("pending on enable", queue, file);
  if (write(file, "f", 1) != 1 || change(queue, file, EV_DISABLE, 0)) goto done;
  if (change(queue, file, EV_ENABLE, notes)) goto done;
  observed("changes before mask update", queue, file);
  if (change(queue, file, EV_ADD, NOTE_DELETE | NOTE_LINK)) goto done;
  if (fchmod(file, 0600)) goto done;
  quiet("replaced mask", queue);
  if (unlinkat(dir, "before", 0)) goto done;
  observed("file unlink", queue, file);
  close(file);
  file = -1;
  quiet("file close", queue);
  if (aliases(dir, queue)) goto done;
  ABI_END();
done:
  if (file >= 0) close(file);
  if (queue >= 0) close(queue);
  if (dir >= 0) {
    unlinkat(dir, "before", 0);
    unlinkat(dir, "after", 0);
    close(dir);
  }
  rmdir(path);
  return 0;
}
