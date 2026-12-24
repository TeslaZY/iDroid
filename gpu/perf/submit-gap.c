// SPDX-License-Identifier: GPL-3.0-or-later
// An isolated Vulkan 1.3 submission with a randomized gap after the last
// fence. No swapchain, guest, queue grouping, imported memory or semaphore.
#include <errno.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <vulkan/vulkan.h>

#define REQUIRE(x) do { if (!(x)) { fprintf(stderr, "failed: %s\n", #x); exit(2); } } while (0)
#define OK(x) REQUIRE((x) == VK_SUCCESS)

static long long now(void) {
  struct timespec t;
  REQUIRE(clock_gettime(CLOCK_MONOTONIC, &t) == 0);
  return t.tv_sec * 1000000000LL + t.tv_nsec;
}

static void until(long long at) {
  struct timespec t = {at / 1000000000, at % 1000000000};
  int err;
  do {
    err = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &t, NULL);
  } while (err == EINTR);
  REQUIRE(!err);
}

int main(int argc, char **argv) {
  bool prime = argc == 2 && !strcmp(argv[1], "--prime");
  REQUIRE(argc == 1 || prime);
  VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
                           .apiVersion = VK_API_VERSION_1_3};
  VkInstanceCreateInfo ic = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,
                             .pApplicationInfo = &app};
  VkInstance inst;
  OK(vkCreateInstance(&ic, NULL, &inst));
  VkPhysicalDevice phy;
  uint32_t count = 1;
  VkResult found = vkEnumeratePhysicalDevices(inst, &count, &phy);
  REQUIRE(count && (found == VK_SUCCESS || found == VK_INCOMPLETE));
  VkPhysicalDeviceProperties props;
  vkGetPhysicalDeviceProperties(phy, &props);
  REQUIRE(props.apiVersion >= VK_API_VERSION_1_3);
  VkQueueFamilyProperties families[32];
  count = 32;
  vkGetPhysicalDeviceQueueFamilyProperties(phy, &count, families);
  uint32_t id = 0;
  while (id < count && (!(families[id].queueFlags & VK_QUEUE_GRAPHICS_BIT) ||
                        !families[id].timestampValidBits))
    ++id;
  REQUIRE(id < count);
  const uint64_t mask = UINT64_MAX >> (64 - families[id].timestampValidBits);
  float priority = 0.5f;
  VkDeviceQueueCreateInfo qc = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
                                .queueFamilyIndex = id, .queueCount = 1,
                                .pQueuePriorities = &priority};
  VkPhysicalDeviceSynchronization2Features sync = {
      .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SYNCHRONIZATION_2_FEATURES};
  VkPhysicalDeviceFeatures2 features = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2,
                                        .pNext = &sync};
  vkGetPhysicalDeviceFeatures2(phy, &features);
  REQUIRE(sync.synchronization2);
  VkDeviceCreateInfo dc = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .pNext = &sync,
                           .queueCreateInfoCount = 1, .pQueueCreateInfos = &qc};
  VkDevice dev;
  OK(vkCreateDevice(phy, &dc, NULL, &dev));
  PFN_vkQueueSubmit2 submit = (PFN_vkQueueSubmit2)vkGetDeviceProcAddr(dev, "vkQueueSubmit2");
  PFN_vkCmdWriteTimestamp2 stamp =
      (PFN_vkCmdWriteTimestamp2)vkGetDeviceProcAddr(dev, "vkCmdWriteTimestamp2");
  REQUIRE(submit && stamp);
  VkQueue queue;
  vkGetDeviceQueue(dev, id, 0, &queue);
  VkBufferCreateInfo bc = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
                           .size = prime ? 16u << 20 : 256u << 10,
                           .usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT};
  VkBuffer buffer;
  OK(vkCreateBuffer(dev, &bc, NULL, &buffer));
  VkMemoryRequirements req;
  vkGetBufferMemoryRequirements(dev, buffer, &req);
  VkPhysicalDeviceMemoryProperties mp;
  vkGetPhysicalDeviceMemoryProperties(phy, &mp);
  uint32_t type = 0;
  while (type < mp.memoryTypeCount &&
         (!(req.memoryTypeBits & (1u << type)) ||
          !(mp.memoryTypes[type].propertyFlags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT)))
    ++type;
  REQUIRE(type < mp.memoryTypeCount);
  VkMemoryAllocateInfo ma = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
                             .allocationSize = req.size, .memoryTypeIndex = type};
  VkDeviceMemory memory;
  OK(vkAllocateMemory(dev, &ma, NULL, &memory));
  OK(vkBindBufferMemory(dev, buffer, memory, 0));
  VkQueryPoolCreateInfo query = {.sType = VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO,
                                 .queryType = VK_QUERY_TYPE_TIMESTAMP, .queryCount = 2};
  VkQueryPool queries;
  OK(vkCreateQueryPool(dev, &query, NULL, &queries));
  VkCommandPoolCreateInfo pc = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
                                .queueFamilyIndex = id};
  VkCommandPool pool;
  OK(vkCreateCommandPool(dev, &pc, NULL, &pool));
  VkCommandBufferAllocateInfo alloc = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
                                       .commandPool = pool, .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY,
                                       .commandBufferCount = 1};
  VkCommandBuffer cmd, warm = VK_NULL_HANDLE;
  OK(vkAllocateCommandBuffers(dev, &alloc, &cmd));
  VkCommandBufferBeginInfo begin = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
  OK(vkBeginCommandBuffer(cmd, &begin));
  vkCmdResetQueryPool(cmd, queries, 0, 2);
  stamp(cmd, VK_PIPELINE_STAGE_2_TOP_OF_PIPE_BIT, queries, 0);
  vkCmdFillBuffer(cmd, buffer, 0, 256u << 10, 0x55555555);
  stamp(cmd, VK_PIPELINE_STAGE_2_BOTTOM_OF_PIPE_BIT, queries, 1);
  OK(vkEndCommandBuffer(cmd));
  if (prime) {
    OK(vkAllocateCommandBuffers(dev, &alloc, &warm));
    OK(vkBeginCommandBuffer(warm, &begin));
    vkCmdResetQueryPool(warm, queries, 0, 2);
    stamp(warm, VK_PIPELINE_STAGE_2_TOP_OF_PIPE_BIT, queries, 0);
    VkMemoryBarrier barrier = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
                               .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
                               .dstAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT};
    for (int j = 0; j < 8; ++j) {
      if (j)
        vkCmdPipelineBarrier(warm, VK_PIPELINE_STAGE_TRANSFER_BIT,
                             VK_PIPELINE_STAGE_TRANSFER_BIT, 0, 1, &barrier, 0, NULL, 0, NULL);
      vkCmdFillBuffer(warm, buffer, 0, bc.size, (uint32_t)j);
    }
    stamp(warm, VK_PIPELINE_STAGE_2_BOTTOM_OF_PIPE_BIT, queries, 1);
    OK(vkEndCommandBuffer(warm));
  }
  VkCommandBufferSubmitInfo command = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_SUBMIT_INFO,
                                      .commandBuffer = cmd};
  VkSubmitInfo2 batch = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO_2,
                         .commandBufferInfoCount = 1, .pCommandBufferInfos = &command};
  VkFenceCreateInfo fc = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
  VkFence fence;
  OK(vkCreateFence(dev, &fc, NULL, &fence));
  unsigned gaps[] = {0, 500, 1000, 1300, 1500, 1700, 1800, 1900, 2000, 2100,
                     2200, 2400, 2600, 3000, 4000, 5000, 7000, 10000};
  enum { buckets = sizeof(gaps) / sizeof(gaps[0]), rounds = 100 };
  static struct {
    unsigned gap;
    long long since, submit, wait, gpu, between, prime_ns, before;
  } data[buckets * rounds];
  long long done = now();
  uint64_t previous = 0;
  unsigned seed = 1;
  for (int r = -1; r < rounds; ++r) {
    for (int i = buckets - 1; i > 0; --i) {
      seed = seed * 1664525u + 1013904223u;
      unsigned j = (seed >> 8) % (i + 1);
      unsigned tmp = gaps[i];
      gaps[i] = gaps[j];
      gaps[j] = tmp;
    }
    for (int i = 0; i < buckets; ++i) {
      long long prime_ns = 0;
      if (prime) {
        OK(vkResetFences(dev, 1, &fence));
        command.commandBuffer = warm;
        OK(submit(queue, 1, &batch, fence));
        OK(vkWaitForFences(dev, 1, &fence, VK_TRUE, 2000000000ULL));
        done = now();
        uint64_t t[2];
        OK(vkGetQueryPoolResults(dev, queries, 0, 2, sizeof t, t, 8,
                                 VK_QUERY_RESULT_64_BIT | VK_QUERY_RESULT_WAIT_BIT));
        previous = t[1];
        prime_ns = (long long)(((t[1]-t[0]) & mask) * (double)props.limits.timestampPeriod);
        command.commandBuffer = cmd;
      }
      OK(vkResetFences(dev, 1, &fence));
      if (gaps[i])
        until(done + 1000LL * gaps[i]);
      long long before = now();
      OK(submit(queue, 1, &batch, fence));
      long long after = now();
      OK(vkWaitForFences(dev, 1, &fence, VK_TRUE, 2000000000ULL));
      long long end = now();
      uint64_t ticks[2];
      OK(vkGetQueryPoolResults(dev, queries, 0, 2, sizeof ticks, ticks, 8,
                               VK_QUERY_RESULT_64_BIT | VK_QUERY_RESULT_WAIT_BIT));
      if (r >= 0) {
        int k = r*buckets+i;
        data[k].gap = gaps[i];
        data[k].since = before-done;
        data[k].submit = after-before;
        data[k].wait = end-after;
        double ns = props.limits.timestampPeriod;
        data[k].gpu = (long long)(((ticks[1]-ticks[0]) & mask)*ns);
        data[k].between = (long long)(((ticks[0]-previous) & mask)*ns);
        data[k].prime_ns = prime_ns;
        data[k].before = before;
      }
      done = end;
      previous = ticks[1];
    }
  }
  printf("# %s driver=%x tick=%.6f\n", props.deviceName, props.driverVersion,
         props.limits.timestampPeriod);
  puts("# gap_us since_fence_ns submit_ns wait_ns gpu_ns previous_end_to_start_ns prime_ns enter_ns");
  for (int k = 0; k < buckets*rounds; ++k)
    printf("%u %lld %lld %lld %lld %lld %lld %lld\n", data[k].gap, data[k].since, data[k].submit,
           data[k].wait, data[k].gpu, data[k].between, data[k].prime_ns, data[k].before);
  vkDestroyFence(dev, fence, NULL);
  vkDestroyCommandPool(dev, pool, NULL);
  vkDestroyQueryPool(dev, queries, NULL);
  vkDestroyBuffer(dev, buffer, NULL);
  vkFreeMemory(dev, memory, NULL);
  vkDestroyDevice(dev, NULL);
  vkDestroyInstance(inst, NULL);
  return 0;
}
