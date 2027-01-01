// SPDX-License-Identifier: GPL-3.0-or-later

#include "sandbox.h"

#include <fcntl.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <unistd.h>

#include <atomic>
#include <cerrno>
#include <cstring>
#include <mutex>
#include <new>
#include <string>
#include <vector>

#include "darwin.h"
#include "log.h"
#include "path.h"
#include "proc.h"
#include "sbpl.h"
#include "shm.h"
#include "trap.h"

namespace idroid::sandbox {
namespace {

namespace d = idroid::darwin;

struct SharedKey {
  uint8_t key[kKeyLen];
  bool ready;
};

SharedKey* g_shared = nullptr;

// Per-process consumed sandbox extensions and cached executable privilege bits.
// Protected by g_ext_mu (locked across fork_guest() via before_fork/after_fork).
std::mutex g_ext_mu;
ExtensionTable g_exts;
// What the executable's temporary-exception path entitlements give it (PolicyContext::grants):
// kept apart from g_exts, so sandbox_extension_release cannot take them away. Cleared at exec.
ExtensionTable g_grants;
bool g_bypass_entitlement = false;
bool g_container_manager_entitlement = false;
RootlessInstall g_rootless_install;  // this process's; a spawned one starts with its parent's
char g_exe_path[path::kMax] = {};
// The bundle this process's executable is in (/private/var/containers/Bundle/Application/<ID>),
// set at exec: another app's bundle is not this process's to write.
char g_self_bundle[kMaxPathLen] = {};

bool fill_random_key(uint8_t out[kKeyLen]) {
  size_t got = 0;
  while (got < kKeyLen) {
    ssize_t n = getrandom(out + got, kKeyLen - got, 0);
    if (n > 0) {
      got += static_cast<size_t>(n);
      continue;
    }
    if (n < 0 && errno == EINTR) continue;
    break;
  }
  if (got == kKeyLen) return true;
  int fd = open("/dev/urandom", O_RDONLY | O_CLOEXEC);
  if (fd < 0) return false;
  while (got < kKeyLen) {
    ssize_t n = read(fd, out + got, kKeyLen - got);
    if (n > 0) {
      got += static_cast<size_t>(n);
      continue;
    }
    if (n < 0 && errno == EINTR) continue;
    close(fd);
    return false;
  }
  close(fd);
  return true;
}

const char* guest_path_from_host(const char* host_path) {
  if (!host_path || !host_path[0]) return nullptr;
  const size_t rlen = path::root_len() > 1 ? path::root_len() : 0;
  if (rlen > 0 && strncmp(host_path, path::root(), rlen) != 0) return nullptr;
  const char* g = host_path + rlen;
  if (g[0] == '/') return g;
  if (g[0] == '\0') return "/";
  return nullptr;
}

bool resolve_subject_canonical(const char* subj, char* out, size_t cap) {
  if (!subj || subj[0] != '/') return false;
  char hp[path::kMax], canon[path::kMax];
  if (path::resolve(subj, true, hp, canon) == 0 && canon[0] == '/') {
    return normalize_guest_path(canon, out, cap);
  }
  return normalize_guest_path(subj, out, cap);
}

bool current_self_container(char* out, size_t cap) {
  return proc::self_container(out, cap);
}

// Whether System Integrity Protection's paths are closed to this process.
bool sip_guards_self() { return d::g_macos_ssv && !g_rootless_install.may_write; }

bool evaluate_guest_path_denied(const char* guest_path, bool need_write,
                                bool test_existence = false) {
  if (should_deny_macos_sip_write(sip_guards_self(), guest_path, need_write)) return true;
  if (!g_shared || !g_shared->ready) return false;
  const uint32_t euid = proc::cred().euid;
  if (euid == 0 || g_bypass_entitlement) return false;
  if (!is_potentially_protected_path(guest_path, test_existence)) return false;
  if (!proc::has_container()) return false;

  char self_container[kMaxPathLen];
  if (!current_self_container(self_container, sizeof self_container)) return false;

  char norm[kMaxSubjectLen];
  if (!target_requires_extension(self_container, guest_path, norm, sizeof norm, test_existence,
                                 g_self_bundle))
    return false;

  std::lock_guard<std::mutex> lock(g_ext_mu);
  if (g_exts.allows(norm, need_write)) return false;
  return !exception_grants_allow(&g_grants, norm, need_write);
}

void load_exception_grants(const char* exe, const char* key, Access access) {
  char paths[2048];
  const int n = trap::entitlement_strings(exe, key, paths, sizeof paths);
  std::lock_guard<std::mutex> lock(g_ext_mu);
  const char* p = paths;
  for (int i = 0; i < n; ++i, p += strlen(p) + 1) {
    if (p[0] == '/') g_grants.add(access, p);
  }
}

}  // namespace

void init() {
  g_shared = shm::make<SharedKey>();
  if (!fill_random_key(g_shared->key)) fatal("sandbox: cannot generate per-boot HMAC key");
  g_shared->ready = true;
}

void before_fork() { g_ext_mu.lock(); }

void after_fork(bool is_child) {
  if (is_child) new (&g_ext_mu) std::mutex();
  else g_ext_mu.unlock();
}

void on_exec(const char* canonical_exe_path) {
  {
    std::lock_guard<std::mutex> lock(g_ext_mu);
    g_exts.clear();
    g_grants.clear();
  }
  g_bypass_entitlement = false;
  g_container_manager_entitlement = false;
  if (d::g_macos_ssv) {
    char yes[8];
    const bool sealed = d::is_macos_sealed_guest_path(canonical_exe_path);
    g_rootless_install = g_rootless_install.after_exec(
        sealed,
        sealed && trap::entitlement(canonical_exe_path, "com.apple.rootless.install", yes, sizeof yes),
        sealed && trap::entitlement(canonical_exe_path, "com.apple.rootless.install.heritable", yes, sizeof yes));
  }
  g_exe_path[0] = '\0';
  g_self_bundle[0] = '\0';
  if (!canonical_exe_path || !canonical_exe_path[0]) {
    proc::set_sandbox_bypass(false);
    return;
  }

  snprintf(g_exe_path, sizeof g_exe_path, "%s", canonical_exe_path);
  extract_app_bundle_root(canonical_exe_path, g_self_bundle, sizeof g_self_bundle);
  load_exception_grants(canonical_exe_path, "com.apple.security.temporary-exception.files.absolute-path.read-only",
                        Access::kReadOnly);
  load_exception_grants(canonical_exe_path, "com.apple.security.temporary-exception.files.absolute-path.read-write",
                        Access::kReadWrite);
  char val[16];
  if (trap::entitlement(canonical_exe_path, "com.apple.private.security.container-manager", val,
                        sizeof val) ||
      trap::entitlement(canonical_exe_path, "com.apple.private.sandbox.container-manager", val,
                        sizeof val)) {
    g_container_manager_entitlement = true;
    g_bypass_entitlement = true;
  }
  if (!g_bypass_entitlement &&
      (trap::entitlement(canonical_exe_path, "com.apple.private.security.no-sandbox", val,
                         sizeof val) ||
       trap::entitlement(canonical_exe_path, "com.apple.private.security.storage.AppDataContainers",
                         val, sizeof val))) {
    g_bypass_entitlement = true;
  }
  proc::set_sandbox_bypass(g_bypass_entitlement);
}

bool profile_vault_denied(const char* host_path, int fd) {
  // Profiles are not evaluated, but the vault that caches compiled ones is one no profile opens
  // to its own process: WFSandboxEnter (siriactionsd, BackgroundShortcutRunner) fills it before
  // applying the profile, then lists it and exits unless refused (NSFileReadNoPermissionError),
  // even as root. Other vaults stay open to their entitled, sandboxed owners (ThumbnailsAgent's
  // com.apple.QuickLook.thumbnailcache). The storage class test is #4020's.
  return proc::sandboxed(proc::self_pid()) && profile_vault(host_path, fd);
}


// The process's own, kept across fork and exec (ikernel's memory is the process's): the
// profile sandbox-exec was given, until it applies it (its text, or the file it names: read
// then, when sandbox-exec has read it itself, and only a regular file: never a pipe's or
// a device's data taken from it, nor an exec held up); the profiles applied, never freed (a
// later apply adds one: g_applied is replaced, the old list kept for a check reading it).
namespace {
std::string* g_held;
std::string* g_held_file;
sbpl::Params* g_held_params;
std::atomic<const std::vector<sbpl::Policy>*> g_applied{nullptr};
std::atomic<int> g_denials_logged{0};

void drop_held() {
  delete g_held;
  delete g_held_file;
  delete g_held_params;
  g_held = g_held_file = nullptr;
  g_held_params = nullptr;
}

// The profile file `file` names (a guest path, as sandbox-exec was given it), if it is a
// regular file: opened without waiting (a FIFO's writer), at most 1 MiB.
bool read_profile_file(const std::string& file, std::string* text) {
  char host[path::kMax];
  if (path::resolve(file.c_str(), true, host) != 0) return false;
  int fd = open(host, O_RDONLY | O_NONBLOCK | O_NOCTTY | O_CLOEXEC);
  if (fd < 0) return false;
  struct stat st;
  bool ok = fstat(fd, &st) == 0 && S_ISREG(st.st_mode);
  char buf[4096];
  ssize_t n;
  while (ok && (n = read(fd, buf, sizeof buf)) > 0 && text->size() < (1u << 20)) text->append(buf, static_cast<size_t>(n));
  close(fd);
  return ok;
}
}  // namespace

void exec_profile(const char* guest_path, const char* const* argv) {
  drop_held();
  if (!guest_path || strcmp(guest_path, "/usr/bin/sandbox-exec") != 0 || !argv || !argv[0]) return;
  std::string text, file;
  sbpl::Params params;
  bool have = false;
  for (int i = 1; argv[i] && argv[i][0] == '-'; ++i) {
    const char* o = argv[i];
    if (strcmp(o, "--") == 0) break;
    if (strcmp(o, "-p") == 0 && argv[i + 1]) {
      text = argv[++i];
      file.clear();
      have = true;
    } else if (strcmp(o, "-f") == 0 && argv[i + 1]) {
      file = argv[++i];  // read when applied
      text.clear();
      have = true;
    } else if (strcmp(o, "-D") == 0 && argv[i + 1]) {
      const char* kv = argv[++i];
      const char* eq = strchr(kv, '=');
      if (eq) params.emplace_back(std::string(kv, eq), std::string(eq + 1));
    } else if (strcmp(o, "-n") == 0 && argv[i + 1]) {
      ++i;  // a named system profile: not one whose text is here
    }
  }
  if (!have) return;
  if (file.empty()) g_held = new std::string(std::move(text));
  else g_held_file = new std::string(std::move(file));
  g_held_params = new sbpl::Params(std::move(params));
}

void apply_profile() {
  if (g_held_file) {
    std::string text;
    if (!read_profile_file(*g_held_file, &text)) {
      logf("ikernel: sandbox-exec profile %s not read (not a regular file): its writes are not enforced",
           g_held_file->c_str());
      drop_held();
      return;
    }
    g_held = new std::string(std::move(text));
  }
  if (!g_held) return;
  sbpl::Policy policy;
  std::string why;
  if (!sbpl::parse(*g_held, g_held_params ? *g_held_params : sbpl::Params{}, &policy, &why)) {
    logf("ikernel: sandbox-exec profile not read (%s): its writes are not enforced", why.c_str());
  } else {
    if (policy.unsupported)
      logf("ikernel: sandbox-exec profile: %d file-write rule(s) with filters not enforced", policy.unsupported);
    const std::vector<sbpl::Policy>* before = g_applied.load();
    auto* now = new std::vector<sbpl::Policy>(before ? *before : std::vector<sbpl::Policy>{});
    now->push_back(std::move(policy));
    g_applied.store(now);
  }
  drop_held();
}

// The guest's name of a device node the resolver handed through to the host's (path.cpp:
// /dev/X is the host's /dev/X, a PTY slave /dev/ttysNNN the host's /dev/pts/N), as a profile
// names it: /dev/stdin, stdout and stderr as the descriptors they are (/dev/fd/N). Null for a
// path that is not one.
static const char* device_guest_path(const char* host_path, char* buf, size_t cap) {
  if (!host_path || strncmp(host_path, "/dev/", 5) != 0) return nullptr;
  const char* name = host_path + 5;
  unsigned pt = 0;
  bool digits = strncmp(name, "pts/", 4) == 0 && name[4];
  for (const char* p = name + 4; digits && *p; ++p) {
    if (*p < '0' || *p > '9' || pt > 1000000u) digits = false;
    else pt = pt * 10 + static_cast<unsigned>(*p - '0');
  }
  if (digits) snprintf(buf, cap, "/dev/ttys%03u", pt);
  else if (strcmp(name, "stdin") == 0) snprintf(buf, cap, "/dev/fd/0");
  else if (strcmp(name, "stdout") == 0) snprintf(buf, cap, "/dev/fd/1");
  else if (strcmp(name, "stderr") == 0) snprintf(buf, cap, "/dev/fd/2");
  else return host_path;
  return buf;
}

bool write_denied(const char* guest) {
  const std::vector<sbpl::Policy>* applied = g_applied.load();
  if (!applied || !guest) return false;
  char dev[64];
  if (const char* name = device_guest_path(guest, dev, sizeof dev)) guest = name;
  for (const sbpl::Policy& p : *applied)
    if (sbpl::write_denied(p, guest)) {
      if (g_denials_logged.fetch_add(1) < 32) logf("ikernel: sandbox: deny file-write* %s", guest);
      return true;
    }
  return false;
}

bool host_path_denied(const char* host_path, bool need_write) {
  const char* guest = guest_path_from_host(host_path);
  if (!guest) {
    // A device node (the host's, outside the root): only a profile's write rules apply to it.
    return need_write && strncmp(host_path, "/dev/", 5) == 0 && write_denied(host_path);
  }
  if (need_write && write_denied(guest)) return true;
  if (should_deny_macos_sip_write(sip_guards_self(), guest, need_write)) return true;
  if (!g_shared || !g_shared->ready) return false;
  return evaluate_guest_path_denied(guest, need_write);
}

bool guest_path_denied(const char* guest_path, bool need_write) {
  if (!guest_path || guest_path[0] != '/') return false;
  if (need_write && write_denied(guest_path)) return true;
  if (should_deny_macos_sip_write(sip_guards_self(), guest_path, need_write)) return true;
  if (!g_shared || !g_shared->ready) return false;
  return evaluate_guest_path_denied(guest_path, need_write);
}

bool fd_denied(int fd, bool need_write) {
  if (!d::g_macos_ssv || !need_write || fd < 0) return false;
  char proc[32], buf[path::kMax];
  path::format_proc_self_fd(proc, sizeof proc, fd);
  ssize_t n = readlink(proc, buf, sizeof buf - 1);
  if (n <= 0) return false;
  buf[n] = '\0';
  return host_path_denied(buf, true);
}

CheckResult check_path_for_pid(int32_t target_pid, const char* guest_path, bool need_write,
                               bool test_existence) {
  if (!guest_path || guest_path[0] != '/') return CheckResult::kAllow;
  // Sealed System paths are enforced as EROFS by is_read_only_host_path()/is_read_only_fd();
  // SIP-protected Data paths are enforced as EPERM by evaluate_guest_path_denied()/fd_denied().
  const bool self = target_pid == 0 || target_pid == proc::self_pid();
  const bool macos_write_denied =
      should_deny_macos_sip_write(self ? sip_guards_self() : d::g_macos_ssv, guest_path, need_write) ||
      (d::g_macos_ssv && need_write && d::is_macos_sealed_guest_path(guest_path));
  if (self) {
    if (macos_write_denied) return CheckResult::kDeny;
    if (need_write && write_denied(guest_path)) return CheckResult::kDeny;  // as a write would be
    if (!g_shared || !g_shared->ready) return CheckResult::kAllow;
    return evaluate_guest_path_denied(guest_path, need_write, test_existence)
               ? CheckResult::kDeny
               : CheckResult::kAllow;
  }
  proc::Cred cred{};
  if (!proc::cred_of_pid(target_pid, &cred)) return CheckResult::kNoSuchProcess;
  if (macos_write_denied) return CheckResult::kDeny;
  if (!g_shared || !g_shared->ready) return CheckResult::kAllow;
  if (cred.euid == 0) return CheckResult::kAllow;

  char target_container[kMaxPathLen];
  if (!proc::container_of_pid(target_pid, target_container, sizeof target_container)) {
    return CheckResult::kAllow;
  }

  char norm[kMaxSubjectLen];
  char target_bundle[kMaxPathLen] = {};
  {
    char image[path::kMax];
    proc::ExecImage img;
    if (proc::image_of(target_pid, image, sizeof image, &img))
      extract_app_bundle_root(image, target_bundle, sizeof target_bundle);
  }
  if (!target_requires_extension(target_container, guest_path, norm, sizeof norm,
                                 test_existence, target_bundle)) {
    return CheckResult::kAllow;
  }

  // Use the running image's bypass decision published at exec (stable even if the binary on
  // disk is replaced while target_pid remains alive).
  if (proc::sandbox_bypass_of_pid(target_pid)) {
    return CheckResult::kAllow;
  }

  // Consumed sandbox extensions are process-local, so cross-process queries for a protected
  // path (another app's Data container or /private/var/{Keychains,keybags}) cannot determine
  // whether the target holds a matching extension; report ENOTSUP instead of unconditional allow.
  return CheckResult::kUnsupported;
}

bool caller_may_manage_containers() {
  char self_container[kMaxPathLen];
  current_self_container(self_container, sizeof self_container);
  return may_manage_containers(proc::cred().euid, g_container_manager_entitlement,
                               g_bypass_entitlement, self_container, g_exe_path);
}

int issue_extension(const char* ext_class, uint32_t type, const char* subject, uint64_t flags,
                    int32_t target_pid, char* out_tok, size_t out_cap) {
  if (!g_shared || !g_shared->ready) return d::ENOSYS_;
  if (!ext_class || !ext_class[0] || !subject) return d::EINVAL_;
  if (strlen(ext_class) >= kMaxClassLen || strlen(subject) >= kMaxSubjectLen) return d::EINVAL_;
  if (strchr(ext_class, ';') != nullptr) return d::EINVAL_;

  const char* token_subject = subject;
  char canon_subject[kMaxSubjectLen];
  const bool is_container = strcmp(ext_class, "com.apple.sandbox.container") == 0;
  if (is_container) {
    if (!caller_may_manage_containers()) return d::EPERM_;
  } else {
    Access mode = classify_extension(ext_class, type, subject);
    if (mode != Access::kNone) {
      if (!resolve_subject_canonical(subject, canon_subject, sizeof canon_subject)) return d::EINVAL_;
      if (evaluate_guest_path_denied(canon_subject, mode == Access::kReadWrite)) return d::EPERM_;
      // Authenticate the canonical file subject established at issuance so later symlink/alias
      // mutations between issue and consume cannot redirect or invalidate the grant.
      token_subject = canon_subject;
    }
  }

  TokenFields f{};
  f.target_pid = target_pid;
  f.type = type;
  f.flags = flags;
  snprintf(f.ext_class, sizeof f.ext_class, "%s", ext_class);
  snprintf(f.subject, sizeof f.subject, "%s", token_subject);
  if (!issue_token(g_shared->key, f, out_tok, out_cap)) return d::EINVAL_;
  return 0;
}

int consume_extension(const char* tok, size_t tok_len, int64_t* handle_out,
                      char* container_out, size_t container_cap) {
  if (!g_shared || !g_shared->ready) return d::ENOSYS_;
  if (container_out && container_cap > 0) container_out[0] = '\0';
  TokenFields f{};
  if (!verify_token(g_shared->key, tok, tok_len, proc::self_pid(), &f)) return d::EINVAL_;

  const bool is_container = strcmp(f.ext_class, "com.apple.sandbox.container") == 0;
  // A container's access is decided in assign_container, once the caller has its handle.
  Access mode = is_container ? Access::kNone : classify_extension(f.ext_class, f.type, f.subject);
  char canon[kMaxPathLen] = {};
  if (mode != Access::kNone) {
    // Use the already-canonicalized subject authenticated in the token without re-resolving
    // filesystem aliases at consume time.
    if (!normalize_guest_path(f.subject, canon, sizeof canon)) return d::EINVAL_;
  }

  int64_t handle = -1;
  {
    std::lock_guard<std::mutex> lock(g_ext_mu);
    handle = g_exts.add(mode, canon);
  }
  if (handle < 0) return d::ENOMEM_;

  if (is_container && container_out && container_cap > 0) {
    snprintf(container_out, container_cap, "%s", f.subject);
  }
  if (handle_out) *handle_out = handle;
  return 0;
}

int container_expected(uint64_t uargs) {
  uint64_t out[2];
  if (!trap::copy_in(out, uargs, sizeof out)) return d::EFAULT_;
  // The first answer is whether the caller was given a container. The second one's meaning is
  // not known; zero is what the caller finds when nothing is written.
  const uint64_t answer[2] = {proc::container_expected() ? 1u : 0u, 0};
  // Both or neither: the second target is tried with its own bytes before the first is written.
  uint64_t old;
  if (out[1] && (!trap::copy_in(&old, out[1], sizeof old) || !trap::copy_out(out[1], &old, sizeof old)))
    return d::EFAULT_;
  for (int i = 0; i < 2; ++i)
    if (out[i] && !trap::copy_out(out[i], &answer[i], sizeof answer[i])) return d::EFAULT_;
  return 0;
}

void assign_container(int64_t handle, const char* path) {
  if (proc::consume_container(path)) return;
  std::lock_guard<std::mutex> lock(g_ext_mu);
  g_exts.grant(handle, Access::kReadWrite, path);  // not if it was released meanwhile
}

int release_extension(int64_t handle) {
  if (handle <= 0) return d::EINVAL_;
  std::lock_guard<std::mutex> lock(g_ext_mu);
  return g_exts.release(handle) ? 0 : d::ENOENT_;
}

}  // namespace idroid::sandbox
