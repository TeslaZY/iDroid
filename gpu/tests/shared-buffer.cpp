// SPDX-License-Identifier: GPL-3.0-or-later
// Standalone Android Vulkan buffer test. No guest or window required.
// Build instructions and interpretation: docs/gpu/xring-o3-s11-shared-buffer.md.
// No arguments: host pointers. --blob: Android allocation. --export: Vulkan allocation.
// An incompatible mask is a valid result. Only roundtrip=pass confirms a data transfer.
#define VK_USE_PLATFORM_ANDROID_KHR
#include <android/hardware_buffer.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>
#include <vulkan/vulkan.h>

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

namespace {
constexpr auto kHost = VK_EXTERNAL_MEMORY_HANDLE_TYPE_HOST_ALLOCATION_BIT_EXT;
// Keep in step with metal2vulkan-runtime/src/floor.rs BUFFER_USAGE.
constexpr VkBufferUsageFlags kTransfer =
    VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT;
constexpr VkBufferUsageFlags kAll =
    kTransfer | VK_BUFFER_USAGE_UNIFORM_TEXEL_BUFFER_BIT |
    VK_BUFFER_USAGE_STORAGE_TEXEL_BUFFER_BIT | VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT |
    VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_INDEX_BUFFER_BIT |
    VK_BUFFER_USAGE_VERTEX_BUFFER_BIT | VK_BUFFER_USAGE_INDIRECT_BUFFER_BIT |
    VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT;
static_assert(kAll == 0x201ff);

void check(VkResult result, const char* step) {
  if (result != VK_SUCCESS) {
    std::fprintf(stderr, "%s failed (%d)\n", step, result);
    std::exit(1);
  }
}
#define VK_CHECK(expr) check(expr, #expr)

// Native CPU consumer. Started before the Vulkan instance and given only the
// test buffers via a private socket pair. Each unlock completes before replying.
constexpr uint64_t kRead = AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN;
constexpr uint64_t kWrite = AHARDWAREBUFFER_USAGE_CPU_WRITE_OFTEN;
constexpr auto kAhb = VK_EXTERNAL_MEMORY_HANDLE_TYPE_ANDROID_HARDWARE_BUFFER_BIT_ANDROID;

void send_byte(int sock, char op) {
  if (send(sock, &op, 1, MSG_NOSIGNAL) != 1) std::exit(1);
}

bool pattern(uint8_t* bytes, uint32_t size, unsigned round, bool write) {
  const auto half = size / 2;
  for (uint32_t i = 0; i < size; ++i) {
    const auto value = uint8_t((i % half) * 13 + 3 + round + (i % half) / 4096);
    if (write)
      bytes[i] = i < half ? value : 0;
    else if (bytes[i] != value)
      return false;
  }
  return true;
}

int cpu_peer(int sock) {
  char op;
  while (recv(sock, &op, 1, 0) == 1 && op == 'B') {
    AHardwareBuffer* buffer = nullptr;
    if (AHardwareBuffer_recvHandleFromUnixSocket(sock, &buffer)) return 3;
    AHardwareBuffer_Desc desc{};
    AHardwareBuffer_describe(buffer, &desc);
    if (desc.format != AHARDWAREBUFFER_FORMAT_BLOB || desc.width < 2 || desc.width % 2) return 4;
    for (unsigned round = 0; round < 2; ++round) {
      for (char action : {'W', 'R'}) {
        if (recv(sock, &op, 1, 0) != 1 || op != action) return 5;
        void* mapping = nullptr;
        const bool write = action == 'W';
        const uint64_t usage = desc.usage & (write ? AHARDWAREBUFFER_USAGE_CPU_WRITE_MASK
                                                   : AHARDWAREBUFFER_USAGE_CPU_READ_MASK);
        if (!usage || AHardwareBuffer_lock(buffer, usage, -1, nullptr, &mapping)) return 6;
        const bool good = pattern(static_cast<uint8_t*>(mapping), desc.width, round, write);
        if (AHardwareBuffer_unlock(buffer, nullptr)) return 7;
        send_byte(sock, good ? 'Y' : 'N');
        if (!good) return 8;
      }
    }
    AHardwareBuffer_release(buffer);
  }
  return 0;
}

void exchange(int sock, char action) {
  send_byte(sock, action);
  char reply;
  if (recv(sock, &reply, 1, 0) != 1 || reply != 'Y') {
    std::fprintf(stderr, "AHB CPU step %c failed\n", action);
    std::exit(2);
  }
}

struct Probe {
  int sock;
  PFN_vkGetMemoryAndroidHardwareBufferANDROID get_ahb;
  uint32_t family;
  PFN_vkGetAndroidHardwareBufferPropertiesANDROID ahb_properties;
  VkPhysicalDevice gpu;
  VkDevice device;
  VkQueue queue;
  VkCommandPool pool;
  PFN_vkGetMemoryHostPointerPropertiesEXT query;
  uint32_t visible = 0, coherent = 0, cached = 0;
  uint64_t alignment = 0;

  struct Buffer {
    VkDevice device;
    VkBufferUsageFlags usage;
    VkBuffer buffer;
    VkMemoryRequirements req{};
    VkDeviceMemory memory = VK_NULL_HANDLE;

    Buffer(VkDevice d, VkBufferUsageFlags use, uint32_t size,
           VkExternalMemoryHandleTypeFlagBits type)
        : device(d), usage(use) {
      VkExternalMemoryBufferCreateInfo ext{VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_BUFFER_CREATE_INFO};
      ext.handleTypes = type;
      VkBufferCreateInfo ci{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
      ci.pNext = &ext;
      ci.size = size;
      ci.usage = use;
      ci.sharingMode = VK_SHARING_MODE_EXCLUSIVE;
      VK_CHECK(vkCreateBuffer(device, &ci, nullptr, &buffer));
      vkGetBufferMemoryRequirements(device, buffer, &req);
      std::printf(" listed=%#x required=%llu", req.memoryTypeBits, (unsigned long long)req.size);
    }

    Buffer(const Buffer&) = delete;
    Buffer& operator=(const Buffer&) = delete;

    ~Buffer() {
      vkDestroyBuffer(device, buffer, nullptr);
      if (memory) vkFreeMemory(device, memory, nullptr);
      std::puts("");
    }

    bool bind(uint32_t type, VkDeviceSize bytes, const void* external) {
      if (bytes < req.size || !(req.memoryTypeBits & (1u << type))) return false;
      VkMemoryAllocateFlagsInfo flags{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_FLAGS_INFO};
      flags.flags = VK_MEMORY_ALLOCATE_DEVICE_ADDRESS_BIT;
      flags.pNext = external;
      VkMemoryAllocateInfo info{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
      const bool addressed = usage & VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT;
      info.pNext = addressed ? &flags : external;
      info.allocationSize = bytes;
      info.memoryTypeIndex = type;
      VkDeviceMemory allocated;
      const VkResult result = vkAllocateMemory(device, &info, nullptr, &allocated);
      std::printf(" type=%u alloc=%d", type, result);
      if (result != VK_SUCCESS) return false;
      memory = allocated;
      VK_CHECK(vkBindBufferMemory(device, buffer, memory, 0));
      if (addressed) {
        VkBufferDeviceAddressInfo address{VK_STRUCTURE_TYPE_BUFFER_DEVICE_ADDRESS_INFO};
        address.buffer = buffer;
        auto get_address = reinterpret_cast<PFN_vkGetBufferDeviceAddress>(
            vkGetDeviceProcAddr(device, "vkGetBufferDeviceAddress"));
        if (!get_address || !get_address(device, &address)) std::exit(2);
        std::printf(" address_valid=1");
      }
      return true;
    }
  };

  // Two disjoint halves of a single buffer. The native client owns the AHB
  // between submissions. Release a newly exported allocation before first use.
  void submit(Buffer& b, size_t size, bool native, bool initial_release = false) {
    VkCommandBufferAllocateInfo alloc{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
    alloc.commandPool = pool;
    alloc.commandBufferCount = 1;
    alloc.level = VK_COMMAND_BUFFER_LEVEL_PRIMARY;
    VkCommandBuffer cb;
    VK_CHECK(vkAllocateCommandBuffers(device, &alloc, &cb));
    VkCommandBufferBeginInfo begin{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    VK_CHECK(vkBeginCommandBuffer(cb, &begin));
    VkBufferMemoryBarrier transfer{VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER};
    transfer.buffer = b.buffer;
    transfer.size = VK_WHOLE_SIZE;
    const auto access = VK_ACCESS_TRANSFER_READ_BIT | VK_ACCESS_TRANSFER_WRITE_BIT;
    if (!initial_release) {
      if (native) {
        transfer.srcQueueFamilyIndex = VK_QUEUE_FAMILY_FOREIGN_EXT;
        transfer.dstQueueFamilyIndex = family;
        transfer.dstAccessMask = access;
        vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
                             0, 0, nullptr, 1, &transfer, 0, nullptr);
      }
      VkBufferCopy region{0, size / 2, size / 2};
      vkCmdCopyBuffer(cb, b.buffer, b.buffer, 1, &region);
    }
    if (native) {
      transfer.srcQueueFamilyIndex = family;
      transfer.dstQueueFamilyIndex = VK_QUEUE_FAMILY_FOREIGN_EXT;
      transfer.srcAccessMask = initial_release ? 0 : access;
      transfer.dstAccessMask = 0;
      vkCmdPipelineBarrier(
          cb, initial_release ? VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT : VK_PIPELINE_STAGE_TRANSFER_BIT,
          VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, 0, 0, nullptr, 1, &transfer, 0, nullptr);
    } else {
      VkMemoryBarrier barrier{VK_STRUCTURE_TYPE_MEMORY_BARRIER};
      barrier.srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
      barrier.dstAccessMask = VK_ACCESS_HOST_READ_BIT;
      vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0, 1,
                           &barrier, 0, nullptr, 0, nullptr);
    }
    VK_CHECK(vkEndCommandBuffer(cb));
    VkSubmitInfo info{VK_STRUCTURE_TYPE_SUBMIT_INFO};
    info.commandBufferCount = 1;
    info.pCommandBuffers = &cb;
    VK_CHECK(vkQueueSubmit(queue, 1, &info, VK_NULL_HANDLE));
    VK_CHECK(vkQueueWaitIdle(queue));  // Correctness probe only. No timed frame path.
    vkFreeCommandBuffers(device, pool, 1, &cb);
  }

  void try_pointer(Buffer& b, void* ptr, size_t size) {
    if (!alignment || uintptr_t(ptr) % alignment || size % alignment) {
      std::printf(" skip=alignment");
      return;
    }
    VkMemoryHostPointerPropertiesEXT props{VK_STRUCTURE_TYPE_MEMORY_HOST_POINTER_PROPERTIES_EXT};
    auto result = query(device, kHost, ptr, &props);
    std::printf(" query=%d", result);
    if (result != VK_SUCCESS) return;
    const uint32_t common = props.memoryTypeBits & b.req.memoryTypeBits & visible;
    std::printf(" offered=%#x usable=%#x", props.memoryTypeBits, common);
    if (!common) return;
    uint32_t choices = common & coherent;
    if (!choices) choices = common & cached;
    if (!choices) choices = common;
    const uint32_t index = __builtin_ctz(choices);
    VkImportMemoryHostPointerInfoEXT host{VK_STRUCTURE_TYPE_IMPORT_MEMORY_HOST_POINTER_INFO_EXT};
    host.handleType = kHost;
    host.pHostPointer = ptr;
    if (!b.bind(index, size, &host)) return;
    const bool needs_sync = !(coherent & (1u << index));
    if (needs_sync) {
      void* mapped = nullptr;
      result = vkMapMemory(device, b.memory, 0, VK_WHOLE_SIZE, 0, &mapped);
      std::printf(" map=%d", result);
      if (result != VK_SUCCESS) return;
      if (mapped != ptr) {
        std::printf(" skip=not-in-place");
        vkUnmapMemory(device, b.memory);
        return;
      }
    }
    VkMappedMemoryRange range{VK_STRUCTURE_TYPE_MAPPED_MEMORY_RANGE};
    range.memory = b.memory;
    range.size = VK_WHOLE_SIZE;
    auto bytes = static_cast<uint8_t*>(ptr);
    for (unsigned round = 0; round < 2; ++round) {
      pattern(bytes, size, round, true);
      if (needs_sync) VK_CHECK(vkFlushMappedMemoryRanges(device, 1, &range));
      submit(b, size, false);
      if (needs_sync) VK_CHECK(vkInvalidateMappedMemoryRanges(device, 1, &range));
      if (!pattern(bytes, size, round, false)) std::exit(2);
    }
    if (needs_sync) vkUnmapMemory(device, b.memory);
    std::printf(" roundtrip=pass");
  }

  void run(VkBufferUsageFlags usage, uint32_t size, bool shared) {
    const size_t offset = shared ? size : 0;
    int fd = -1;
    if (shared) {
      fd = memfd_create("idroid-import-test", MFD_CLOEXEC);
      if (fd < 0 || ftruncate(fd, offset + size) != 0) std::exit(1);
    }
    void* ptr = mmap(nullptr, size, PROT_READ | PROT_WRITE,
                     shared ? MAP_SHARED : (MAP_ANONYMOUS | MAP_PRIVATE), fd, offset);
    if (ptr == MAP_FAILED) std::exit(1);
    std::memset(ptr, 0x5a, size);
    std::printf("usage=%#x kind=%s bytes=%u", usage, shared ? "memfd" : "anonymous", size);
    {
      Buffer b(device, usage, size, kHost);
      try_pointer(b, ptr, size);
    }
    munmap(ptr, size);
    if (fd >= 0) close(fd);
  }

  void test_peer(Buffer& b, uint32_t size, AHardwareBuffer* handle) {
    AHardwareBuffer_Desc desc{};
    AHardwareBuffer_describe(handle, &desc);
    std::printf(" desc=%u/%u/%#llx", desc.format, desc.width, (unsigned long long)desc.usage);
    if (desc.format != AHARDWAREBUFFER_FORMAT_BLOB || desc.width != size ||
        !(desc.usage & AHARDWAREBUFFER_USAGE_CPU_WRITE_MASK) ||
        !(desc.usage & AHARDWAREBUFFER_USAGE_CPU_READ_MASK)) {
      std::printf(" skip=cpu-usage-or-layout");
      return;
    }
    send_byte(sock, 'B');
    if (AHardwareBuffer_sendHandleToUnixSocket(handle, sock)) std::exit(1);
    for (int round = 0; round < 2; ++round) {
      exchange(sock, 'W');
      submit(b, size, true);
      exchange(sock, 'R');
    }
    std::printf(" roundtrip=pass");
  }

  void blob(VkBufferUsageFlags usage, uint32_t size, uint64_t cpu_usage) {
    AHardwareBuffer_Desc desc{};
    desc.width = size;
    desc.height = desc.layers = 1;
    desc.format = AHARDWAREBUFFER_FORMAT_BLOB;
    desc.usage = AHARDWAREBUFFER_USAGE_GPU_DATA_BUFFER | cpu_usage;
    AHardwareBuffer* ahb = nullptr;
    int status = AHardwareBuffer_allocate(&desc, &ahb);
    std::printf("usage=%#x kind=blob bytes=%u cpu=%#llx gralloc=%d", usage, size,
                (unsigned long long)cpu_usage, status);
    if (status) {
      std::puts("");
      return;
    }
    VkAndroidHardwareBufferPropertiesANDROID props{
        VK_STRUCTURE_TYPE_ANDROID_HARDWARE_BUFFER_PROPERTIES_ANDROID};
    VK_CHECK(ahb_properties(device, ahb, &props));
    Buffer b(device, usage, size, kAhb);
    const uint32_t common = props.memoryTypeBits & b.req.memoryTypeBits;
    std::printf(" offered=%#x common=%#x", props.memoryTypeBits, common);
    VkImportAndroidHardwareBufferInfoANDROID imp{
        VK_STRUCTURE_TYPE_IMPORT_ANDROID_HARDWARE_BUFFER_INFO_ANDROID};
    imp.buffer = ahb;
    if (common && b.bind(__builtin_ctz(common), props.allocationSize, &imp))
      test_peer(b, size, ahb);
    AHardwareBuffer_release(ahb);
  }

  void export_blob(VkBufferUsageFlags usage, uint32_t size) {
    uint32_t choices;
    {
      std::printf("usage=%#x kind=export bytes=%u", usage, size);
      Buffer b(device, usage, size, kAhb);
      choices = b.req.memoryTypeBits & visible;
      std::printf(" visible=%#x", choices);
    }
    for (uint32_t bits = choices; bits; bits &= bits - 1) {
      std::printf("usage=%#x kind=export-candidate bytes=%u", usage, size);
      Buffer b(device, usage, size, kAhb);
      VkExportMemoryAllocateInfo out{VK_STRUCTURE_TYPE_EXPORT_MEMORY_ALLOCATE_INFO};
      out.handleTypes = kAhb;
      if (!b.bind(__builtin_ctz(bits), b.req.size, &out)) continue;
      VkMemoryGetAndroidHardwareBufferInfoANDROID get{
          VK_STRUCTURE_TYPE_MEMORY_GET_ANDROID_HARDWARE_BUFFER_INFO_ANDROID};
      get.memory = b.memory;
      AHardwareBuffer* handle = nullptr;
      const auto result = get_ahb(device, &get, &handle);
      std::printf(" export=%d", result);
      if (result != VK_SUCCESS) continue;
      submit(b, size, true, true);
      test_peer(b, size, handle);
      AHardwareBuffer_release(handle);
    }
  }
};

int probe(int socket, bool blob, bool exporting = false) {
  VkApplicationInfo app{VK_STRUCTURE_TYPE_APPLICATION_INFO};
  app.apiVersion = VK_API_VERSION_1_3;
  VkInstanceCreateInfo ci{VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
  ci.pApplicationInfo = &app;
  VkInstance instance;
  VK_CHECK(vkCreateInstance(&ci, nullptr, &instance));
  uint32_t count = 0;
  VK_CHECK(vkEnumeratePhysicalDevices(instance, &count, nullptr));
  if (count != 1) return 1;
  Probe p{};
  p.sock = socket;
  VK_CHECK(vkEnumeratePhysicalDevices(instance, &count, &p.gpu));
  VK_CHECK(vkEnumerateDeviceExtensionProperties(p.gpu, nullptr, &count, nullptr));
  std::vector<VkExtensionProperties> exts(count);
  VK_CHECK(vkEnumerateDeviceExtensionProperties(p.gpu, nullptr, &count, exts.data()));
  const char* native[] = {VK_ANDROID_EXTERNAL_MEMORY_ANDROID_HARDWARE_BUFFER_EXTENSION_NAME,
                          VK_EXT_QUEUE_FAMILY_FOREIGN_EXTENSION_NAME};
  const char* host_ext[] = {VK_EXT_EXTERNAL_MEMORY_HOST_EXTENSION_NAME};
  const char** extensions = blob ? native : host_ext;
  const uint32_t n_ext = blob ? 2 : 1;
  for (uint32_t i = 0; i < n_ext; ++i) {
    bool found = false;
    for (auto& e : exts) found |= !std::strcmp(e.extensionName, extensions[i]);
    if (!found) {
      std::printf("missing=%s\n", extensions[i]);
      vkDestroyInstance(instance, nullptr);
      return 1;
    }
  }
  VkPhysicalDeviceExternalMemoryHostPropertiesEXT host{
      VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_MEMORY_HOST_PROPERTIES_EXT};
  VkPhysicalDeviceProperties2 props{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2};
  if (!blob) props.pNext = &host;
  vkGetPhysicalDeviceProperties2(p.gpu, &props);
  p.alignment = host.minImportedHostPointerAlignment;
  VkPhysicalDeviceMemoryProperties mem;
  vkGetPhysicalDeviceMemoryProperties(p.gpu, &mem);
  for (uint32_t i = 0; i < mem.memoryTypeCount; ++i) {
    const auto bits = mem.memoryTypes[i].propertyFlags;
    if (bits & VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT) p.visible |= 1u << i;
    if (bits & VK_MEMORY_PROPERTY_HOST_COHERENT_BIT) p.coherent |= 1u << i;
    if (bits & VK_MEMORY_PROPERTY_HOST_CACHED_BIT) p.cached |= 1u << i;
  }
  std::printf(
      "gpu=%s driver=%u page=%d host_alignment_query=%llu visible=%#x coherent=%#x cached=%#x\n",
      props.properties.deviceName, props.properties.driverVersion, getpagesize(),
      (unsigned long long)p.alignment, p.visible, p.coherent, p.cached);
  VkPhysicalDeviceBufferDeviceAddressFeatures bda{
      VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_BUFFER_DEVICE_ADDRESS_FEATURES};
  VkPhysicalDeviceFeatures2 feat{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2};
  feat.pNext = &bda;
  vkGetPhysicalDeviceFeatures2(p.gpu, &feat);
  if (!bda.bufferDeviceAddress) return 1;
  vkGetPhysicalDeviceQueueFamilyProperties(p.gpu, &count, nullptr);
  std::vector<VkQueueFamilyProperties> families(count);
  vkGetPhysicalDeviceQueueFamilyProperties(p.gpu, &count, families.data());
  uint32_t family = 0;
  while (family < count && !(families[family].queueFlags & VK_QUEUE_GRAPHICS_BIT)) ++family;
  if (family == count) return 1;
  p.family = family;
  float priority = 1;
  VkDeviceQueueCreateInfo q{VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO};
  q.queueCount = 1;
  q.queueFamilyIndex = family;
  q.pQueuePriorities = &priority;
  VkDeviceCreateInfo device{VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO};
  device.queueCreateInfoCount = 1;
  device.pQueueCreateInfos = &q;
  device.pNext = &bda;
  device.enabledExtensionCount = n_ext;
  device.ppEnabledExtensionNames = extensions;
  VK_CHECK(vkCreateDevice(p.gpu, &device, nullptr, &p.device));
  vkGetDeviceQueue(p.device, family, 0, &p.queue);
  if (blob) {
    p.ahb_properties = reinterpret_cast<PFN_vkGetAndroidHardwareBufferPropertiesANDROID>(
        vkGetDeviceProcAddr(p.device, "vkGetAndroidHardwareBufferPropertiesANDROID"));
    p.get_ahb = reinterpret_cast<PFN_vkGetMemoryAndroidHardwareBufferANDROID>(
        vkGetDeviceProcAddr(p.device, "vkGetMemoryAndroidHardwareBufferANDROID"));
    if (!p.ahb_properties || !p.get_ahb) return 1;
  } else {
    p.query = reinterpret_cast<PFN_vkGetMemoryHostPointerPropertiesEXT>(
        vkGetDeviceProcAddr(p.device, "vkGetMemoryHostPointerPropertiesEXT"));
    if (!p.query) return 1;
  }
  VkCommandPoolCreateInfo pool{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
  pool.queueFamilyIndex = family;
  VK_CHECK(vkCreateCommandPool(p.device, &pool, nullptr, &p.pool));
  for (auto usage : {kAll, kTransfer}) {
    VkPhysicalDeviceExternalBufferInfo b{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_BUFFER_INFO};
    b.handleType = blob ? kAhb : kHost;
    b.usage = usage;
    VkExternalBufferProperties ep{VK_STRUCTURE_TYPE_EXTERNAL_BUFFER_PROPERTIES};
    vkGetPhysicalDeviceExternalBufferProperties(p.gpu, &b, &ep);
    const auto flags = ep.externalMemoryProperties.externalMemoryFeatures;
    std::printf("usage=%#x features=%#x\n", usage, flags);
    const auto capability = exporting ? VK_EXTERNAL_MEMORY_FEATURE_EXPORTABLE_BIT
                                      : VK_EXTERNAL_MEMORY_FEATURE_IMPORTABLE_BIT;
    if (!(flags & capability) || (flags & VK_EXTERNAL_MEMORY_FEATURE_DEDICATED_ONLY_BIT)) {
      std::puts("skip=unsupported-or-dedicated-only");
      continue;
    }
    for (uint32_t size : {65536u, 1048576u}) {
      if (blob) {
        if (exporting)
          p.export_blob(usage, size);
        else {
          p.blob(usage, size, kRead | kWrite);
          p.blob(usage, size,
                 AHARDWAREBUFFER_USAGE_CPU_READ_RARELY | AHARDWAREBUFFER_USAGE_CPU_WRITE_RARELY);
        }
        continue;
      }
      p.run(usage, size, false);
      p.run(usage, size, true);
    }
  }
  vkDestroyCommandPool(p.device, p.pool, nullptr);
  vkDestroyDevice(p.device, nullptr);
  vkDestroyInstance(instance, nullptr);
  return 0;
}

}  // namespace

int main(int argc, char** argv) {
  setbuf(stdout, nullptr);
  if (argc == 1) return probe(-1, false);
  if (argc != 2) return 1;
  const bool exporting = !std::strcmp(argv[1], "--export");
  if (!exporting && std::strcmp(argv[1], "--blob")) return 1;
  int ends[2];
  if (socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, ends) != 0) return 1;
  const auto child = fork();
  if (child < 0) return 1;
  if (child == 0) {
    close(ends[0]);
    _exit(cpu_peer(ends[1]));
  }
  close(ends[1]);
  const int result = probe(ends[0], true, exporting);
  close(ends[0]);
  int status = 0;
  if (waitpid(child, &status, 0) < 0 || !WIFEXITED(status) || WEXITSTATUS(status)) return 1;
  return result;
}
