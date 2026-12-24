// SPDX-License-Identifier: GPL-3.0-or-later
//
// Android NDK: aarch64-linux-android33-clang -O2 -Wall -Wextra -Werror
// vulkan-image-binding.c -lvulkan -o vulkan-image-binding
// Run once with "off" and once with "on" on the same stock Vulkan driver.
// No validation layer, swapchain, guest pipeline or device-loss injection.

#include <stdatomic.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vulkan/vulkan.h>

struct Counts { atomic_uint bind, unbind, memory_bind; };

static VKAPI_ATTR VkBool32 VKAPI_CALL on_binding(
    VkDebugUtilsMessageSeverityFlagBitsEXT severity, VkDebugUtilsMessageTypeFlagsEXT types,
    const VkDebugUtilsMessengerCallbackDataEXT *data, void *user) {
  (void)severity;
  if (!(types & VK_DEBUG_UTILS_MESSAGE_TYPE_DEVICE_ADDRESS_BINDING_BIT_EXT)) return VK_FALSE;
  struct Counts *count = user;
  for (const VkBaseInStructure *next = data->pNext; next; next = next->pNext) {
    if (next->sType != VK_STRUCTURE_TYPE_DEVICE_ADDRESS_BINDING_CALLBACK_DATA_EXT) continue;
    const VkDeviceAddressBindingCallbackDataEXT *event = (const void *)next;
    if (!event->size) continue;
    for (uint32_t i = 0; i < data->objectCount; ++i) {
      if (data->pObjects[i].objectType == VK_OBJECT_TYPE_IMAGE) {
        atomic_fetch_add(event->bindingType == VK_DEVICE_ADDRESS_BINDING_TYPE_BIND_EXT ?
                         &count->bind : &count->unbind, 1);
      } else if (data->pObjects[i].objectType == VK_OBJECT_TYPE_DEVICE_MEMORY &&
                 event->bindingType == VK_DEVICE_ADDRESS_BINDING_TYPE_BIND_EXT) {
        atomic_fetch_add(&count->memory_bind, 1);
      }
      if (data->pObjects[i].objectType == VK_OBJECT_TYPE_IMAGE ||
          data->pObjects[i].objectType == VK_OBJECT_TYPE_DEVICE_MEMORY) {
        printf("event=%d type=%d flags=%u object=%#" PRIx64 " address=%#" PRIx64 " size=%" PRIu64 "\n",
               event->bindingType, data->pObjects[i].objectType, event->flags, data->pObjects[i].objectHandle,
               event->baseAddress, event->size);
      }
    }
  }
  return VK_FALSE;
}

static void check(VkResult result, const char *step) {
  if (result == VK_SUCCESS) return;
  fprintf(stderr, "%s: VkResult %d\n", step, result);
  exit(1);
}

int main(int argc, char **argv) {
  if (argc != 2 || (strcmp(argv[1], "off") && strcmp(argv[1], "on"))) return 2;
  unsigned enable = !strcmp(argv[1], "on");
  const VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .apiVersion = VK_API_VERSION_1_2};
  const char *instance_ext = VK_EXT_DEBUG_UTILS_EXTENSION_NAME;
  const VkInstanceCreateInfo instance_info = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,
      .pApplicationInfo = &app, .enabledExtensionCount = 1, .ppEnabledExtensionNames = &instance_ext};
  VkInstance instance;
  check(vkCreateInstance(&instance_info, NULL, &instance), "vkCreateInstance");

  PFN_vkCreateDebugUtilsMessengerEXT create_messenger =
      (PFN_vkCreateDebugUtilsMessengerEXT)vkGetInstanceProcAddr(instance, "vkCreateDebugUtilsMessengerEXT");
  PFN_vkDestroyDebugUtilsMessengerEXT destroy_messenger =
      (PFN_vkDestroyDebugUtilsMessengerEXT)vkGetInstanceProcAddr(instance, "vkDestroyDebugUtilsMessengerEXT");
  if (!create_messenger || !destroy_messenger) return 2;
  struct Counts counters = {0};
  const VkDebugUtilsMessengerCreateInfoEXT messenger_info = {
      .sType = VK_STRUCTURE_TYPE_DEBUG_UTILS_MESSENGER_CREATE_INFO_EXT,
      .messageSeverity = VK_DEBUG_UTILS_MESSAGE_SEVERITY_INFO_BIT_EXT,
      .messageType = VK_DEBUG_UTILS_MESSAGE_TYPE_DEVICE_ADDRESS_BINDING_BIT_EXT,
      .pfnUserCallback = on_binding, .pUserData = &counters};
  VkDebugUtilsMessengerEXT messenger;
  check(create_messenger(instance, &messenger_info, NULL, &messenger), "vkCreateDebugUtilsMessengerEXT");

  uint32_t physical_count = 1;
  VkPhysicalDevice physical;
  VkResult enumerated = vkEnumeratePhysicalDevices(instance, &physical_count, &physical);
  if (enumerated != VK_INCOMPLETE) check(enumerated, "vkEnumeratePhysicalDevices");
  if (!physical_count) return 2;
  VkPhysicalDeviceProperties device_props;
  vkGetPhysicalDeviceProperties(physical, &device_props);

  uint32_t family_count = 0;
  vkGetPhysicalDeviceQueueFamilyProperties(physical, &family_count, NULL);
  VkQueueFamilyProperties *families = calloc(family_count, sizeof *families);
  if (!families) return 2;
  vkGetPhysicalDeviceQueueFamilyProperties(physical, &family_count, families);
  uint32_t family = 0;
  while (family < family_count && !(families[family].queueFlags & VK_QUEUE_GRAPHICS_BIT)) ++family;
  free(families);
  if (family == family_count) return 2;

  const float priority = 1.0f;
  const VkDeviceQueueCreateInfo qinfo = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
      .queueFamilyIndex = family, .queueCount = 1, .pQueuePriorities = &priority};
  VkPhysicalDeviceAddressBindingReportFeaturesEXT feature = {
      .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ADDRESS_BINDING_REPORT_FEATURES_EXT,
  };
  const char *device_ext = VK_EXT_DEVICE_ADDRESS_BINDING_REPORT_EXTENSION_NAME;
  if (enable) {
    VkPhysicalDeviceFeatures2 features = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2, .pNext = &feature};
    vkGetPhysicalDeviceFeatures2(physical, &features);
    if (!feature.reportAddressBinding) {
      fprintf(stderr, "%s does not report address bindings\n", device_props.deviceName);
      destroy_messenger(instance, messenger, NULL);
      vkDestroyInstance(instance, NULL);
      return 2;
    }
  }
  const VkDeviceCreateInfo device_info = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
      .pNext = enable ? &feature : NULL, .queueCreateInfoCount = 1, .pQueueCreateInfos = &qinfo,
      .enabledExtensionCount = enable, .ppEnabledExtensionNames = enable ? &device_ext : NULL};
  VkDevice device;
  check(vkCreateDevice(physical, &device_info, NULL, &device), "vkCreateDevice");
  VkQueue queue;
  vkGetDeviceQueue(device, family, 0, &queue);

  VkImage image;
  const VkImageCreateInfo image_info = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
      .imageType = VK_IMAGE_TYPE_2D, .format = VK_FORMAT_B8G8R8A8_UNORM,
      .extent = {2560, 1706, 1}, .mipLevels = 1, .arrayLayers = 1, .samples = VK_SAMPLE_COUNT_1_BIT,
      .tiling = VK_IMAGE_TILING_OPTIMAL, .usage = VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT};
  check(vkCreateImage(device, &image_info, NULL, &image), "vkCreateImage");
  VkMemoryRequirements needs;
  vkGetImageMemoryRequirements(device, image, &needs);
  uint32_t type = 0;
  while (type < VK_MAX_MEMORY_TYPES && !(needs.memoryTypeBits & (1u << type))) ++type;
  if (type == VK_MAX_MEMORY_TYPES) return 2;
  const VkMemoryAllocateInfo mem_info = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
      .allocationSize = needs.size, .memoryTypeIndex = type};
  VkDeviceMemory memory;
  check(vkAllocateMemory(device, &mem_info, NULL, &memory), "vkAllocateMemory");
  check(vkBindImageMemory(device, image, memory, 0), "vkBindImageMemory");
  printf("fixture image=%#" PRIx64 " memory=%#" PRIx64 " requested_bytes=%" PRIu64 "\n",
         (uint64_t)image, (uint64_t)memory, needs.size);

  const VkCommandPoolCreateInfo pool_info = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
      .queueFamilyIndex = family};
  VkCommandPool pool;
  check(vkCreateCommandPool(device, &pool_info, NULL, &pool), "vkCreateCommandPool");
  const VkCommandBufferAllocateInfo cmd_info = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
      .commandPool = pool, .commandBufferCount = 1};
  VkCommandBuffer cmd;
  check(vkAllocateCommandBuffers(device, &cmd_info, &cmd), "vkAllocateCommandBuffers");
  const VkCommandBufferBeginInfo begin = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
      .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT};
  check(vkBeginCommandBuffer(cmd, &begin), "vkBeginCommandBuffer");
  const VkImageMemoryBarrier barrier = {.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
      .dstAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT, .oldLayout = VK_IMAGE_LAYOUT_UNDEFINED,
      .newLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
      .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED, .image = image,
      .subresourceRange = {.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT, .levelCount = 1, .layerCount = 1}};
  vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
                       0, 0, NULL, 0, NULL, 1, &barrier);
  const VkClearColorValue color = {.float32 = {0.0, 0.5, 1.0, 1.0}};
  vkCmdClearColorImage(cmd, image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, &color, 1, &barrier.subresourceRange);
  check(vkEndCommandBuffer(cmd), "vkEndCommandBuffer");
  const VkSubmitInfo submit = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
      .commandBufferCount = 1, .pCommandBuffers = &cmd};
  VkFence fence;
  const VkFenceCreateInfo finfo = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
  check(vkCreateFence(device, &finfo, NULL, &fence), "vkCreateFence");
  check(vkQueueSubmit(queue, 1, &submit, fence), "vkQueueSubmit");
  check(vkWaitForFences(device, 1, &fence, VK_TRUE, 2000000000ull), "vkWaitForFences");
  vkDestroyFence(device, fence, NULL);
  vkDestroyCommandPool(device, pool, NULL);
  vkDestroyImage(device, image, NULL);
  vkFreeMemory(device, memory, NULL);
  vkDestroyDevice(device, NULL);
  destroy_messenger(instance, messenger, NULL);
  vkDestroyInstance(instance, NULL);

  unsigned binds = atomic_load(&counters.bind), unbinds = atomic_load(&counters.unbind);
  unsigned memory_binds = atomic_load(&counters.memory_bind);
  printf("device=%s mode=%s normal_submit=passed image_bind=%u image_unbind=%u memory_bind=%u\n",
         device_props.deviceName, argv[1], binds, unbinds, memory_binds);
  return enable ? !(binds && unbinds && memory_binds) : 0;
}
