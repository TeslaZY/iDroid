<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# S11 普通缓冲区在玄戒 O3 上的跨进程共享

**结论**　M367FC 上可以由 Vulkan 新建缓冲区，导出 Android 硬件缓冲区（AHB）的 BLOB 句柄，交给另一进程读写。原厂驱动对现成的普通指针和 Android 先分配的 BLOB 都返回了与目标缓冲区不相交的内存类型。这个结果支持试做上传专用池，不能据此删除 `RgfxMemoryShadow`。

使用[独立探针](../../gpu/tests/shared-buffer.cpp)验证，不安装 APK，不改动 S11 窗口或图形路径。探针在平板临时目录运行，已清理。未测桌面 FPS、应用侧分配器命中率、并发负载或黑闪回归。

## 1. 两处同步成本要分别计算

当应用把已有内存交给 Metal 时，下面两次复制可以同时发生。由 iDroid 直接分配的缓冲区可能只经过后半段。

```text
应用原指针
  → 客体 reims bundle 的 RgfxMemoryShadow
  → 客体与 gpu-host 共享的 region / slab
  → 主机 reims-vgpu 的 Copied（导入失败时）
  → Vulkan 缓冲区
```

- **客体侧。** `guest/bundle/src/RgfxBuffer.mm::bufferOverBytes` 能直接利用已有 region。外部地址在无法建立页面映射时，由 `RgfxMemoryShadow` 在提交前检查 CPU 更新，完成时合并可能的 GPU 写入。纹理视图会追到根缓冲区。同一副本在一笔提交内已去重。[计算器样本](xring-o3-s11-shadow.md)中的约 1.11 ms/周期来自这个层次。样本无法识别具体缓冲区。
- **进程边界。** [gpu-host.cpp](../../gpu/host/gpu-host.cpp#L560) 没有协商 `RGFX_FEATURE_PAGES_BUFFERS`，[客体能力答复](../../gpu/host/gpu-host.cpp#L2239)也没有 `kRgfxKextFeaturePagesBlock`。reims 的 `graphics/decode/surface_pages.rs` 要求私有页已经位于可验证且能保持存活的客体 RAM。iDroid 中独立进程的任意指针不能直接交给 gpu-host。共享 IOSurface、普通 region 和私有页是三种不同的入口。
- **主机侧。** `reims-vgpu-vulkan/src/rt_platform/buffer.rs` 路径为 `import_pages → by_pointer → by_dma_buf → refused → copied`。直接导入失败时，`copied.rs::sync_in_part` 与 `merge_back` 根据读写范围和提交状态同步。即使进程间已经共享同一段文件，运行时仍可能保留一份 GPU 副本。

S11 家族一次早期诊断会话在结束时报告了以下累计值。该会话结束时未正常静默退出，覆盖多个应用和多段负载，不能与另一轮计算器拖窗按帧相除。日志没有逐笔保存导入失败的 Vulkan 返回原因。

| 记录 | 结果 |
| --- | ---: |
| `rt-imports-region` / `rt-imports-managed-unified` | 143 / 11 |
| `rt-imports-refused` / `rt-imports-copied` | 154 / 154 |
| `rt-copied-writable-compared-bytes` | 29,637,627,904 B，约 27.60 GiB |
| `rt-copied-in-bytes` / `rt-copied-back-bytes` | 771,801,547 B / 13,538,894 B |
| `rt-copied-writable-sync-ns` | 累计 6.622 s，包含完成时合并的 0.334 s |

比较字节数同时包含提交和完成两侧。仅凭写入量小，不能推断剩余字节都可跳过。全会话累计时间也不能直接换算为可节省的上屏时间。

## 2. 原厂 Vulkan 实测

设备为小米 Pad 9 Pro Max（M367FC / yingtian），Mali-G2-Ultra-NX MC16，驱动原始版本号 `234881024`。主机页和 `minImportedHostPointerAlignment` 均为 4096 B。所有用例分别使用 64 KiB、1 MiB，分别请求与 S11 的 `floor.rs::BUFFER_USAGE` 一致的 `0x201ff` 和仅传输的 `0x3`。

| 分配方式和对照变量 | 外部能力 | 外部内存掩码 | VkBuffer 掩码 | 结果 |
| --- | --- | --- | --- | --- |
| 普通指针，匿名映射 / 共享 memfd | `0x4` | `0x2` | `0x4100` | 8 组无交集 |
| Android 先分配 BLOB，CPU 经常 / 偶尔读写 | `0x6` | `0x2` | `0x4100` | 8 组无交集 |
| Vulkan 先分配，向 CPU 进程导出 BLOB | `0x6` | 由 Vulkan 选类型 8 / 14 | `0x4100` | 8 组通过，每组 2 次写入、复制、读回 |

`0x4` 表示可导入，`0x6` 表示可导入和导出。能力查询通过后，还要核对每个实际分配的类型。普通指针查询成功，但只给出类型 1；缓冲区只接受 8 或 14。按 [Vulkan 缓冲区绑定要求](https://docs.vulkan.org/refpages/latest/refpages/source/vkBindBufferMemory.html)无法绑定。探针在发现无交集时停止该用例，没有发起非法分配。运行时 `import.rs::host_type_for` 在选择一致性或缓存策略前就需要这两个掩码相交。仅放宽一致性要求、改用传输用途或改变 CPU 访问频率均无法消除本次冲突。探针查询实际创建的缓冲区，运行时在创建前用同一描述查询需求。

导出方向用 `VK_EXTERNAL_MEMORY_HANDLE_TYPE_ANDROID_HARDWARE_BUFFER_BIT_ANDROID`，保留原 Vulkan 分配。四组完整用途的设备地址均非零。两种内存类型导出的句柄都报告 BLOB、宽度等于分配字节数、usage 为 `0x1000022`。AHB 与[原有的 DMA-BUF 导出池](xring-o3-s11.md)使用不同的句柄类型，和屏幕走 Reader 或 AHB 直送也相互独立。

### 数据验证

1. 在创建 Vulkan 实例前派生 CPU 子进程。主进程把新缓冲区的访问权交给外部队列族，通过私有 Unix socket 发送 AHB 句柄。
2. 子进程锁定 CPU 写访问，填充前半段的跨页测试图案，清零后半段。解除锁定完成后通知主进程。
3. 主进程从 `VK_QUEUE_FAMILY_FOREIGN_EXT` 取回访问权，用 `vkCmdCopyBuffer` 将前半段复制到不重叠的后半段，再把访问权交还。完成后子进程重新锁定读访问，逐字节检查两段。第二轮改变内容，排除读到上一轮旧值。
4. 探针用独立队列的 `vkQueueWaitIdle` 隔离每一步，仅验证正确性。这次复制专为验证 GPU 能读取和写回数据。没有测量驱动内部是否有隐藏复制，也没有验证无等待的持续提交。

## 3. S11 的接入边界

**优先验证私有上传块。** `RgfxUploads.h` 定义的常规块为 64 KiB。`RgfxUploadPool::take` 和 `RgfxUploadArena` 管理 `set*Bytes` 的暂存区，写入期限和完成回收点都由兼容层掌握。优先统计它在 `rt-copied-*` 中的实际占比。如果占比很低，就不为这条路径引入新池。它和应用已有的无拷贝缓冲区来源不同。

建议的原型边界如下。

- 每块独立交接，或整组使用和释放时间完全相同的块一并交接。使用新的 AHB 句柄通道，不能把 AHB 当作单个 DMA-BUF fd 交给 [现有 PoolTake](../../gpu/host/gpu-host.cpp#L2915) 和 [ikernel 的 mmap 分支](../../kernel/gpu.cpp#L1187)。仅初始化时传句柄，按实际驱动能力决定是否启用。
- 同一时刻只有 CPU 或 GPU 持有该块。CPU 写完必须解锁并传递完成条件，GPU 取回后才能读取。归还时等待最后一个使用者完成，按块和代次核对，跨队列也要覆盖。生产路径不能逐次等待整个队列。每次重新加锁都要更新 CPU 指针，禁止沿用旧的 `chunk->bytes`。
- 照顾失败路径。协商、分配、获取句柄或初次导出失败时保留旧路径。已发布的块先完成或隔离，再释放。超时、取消、设备丢失和跨进程退出都不得提前复用。
- **保留原有外部指针同步。** `newBufferWithBytesNoCopy` 的原指针仍可被应用直接修改。即使将 GPU 一侧换成导出的 BLOB，也不能据此丢掉原内存与目标的比较。对长期可写、跨提交重叠或 GPU 也会写入的缓冲区，先保留现有语义。参见 [Vulkan 主机指针生命周期](https://docs.vulkan.org/refpages/latest/refpages/source/VkImportMemoryHostPointerInfoEXT.html)和 [Android 硬件缓冲区所有权](https://docs.vulkan.org/spec/latest/chapters/memory.html)。

决定是否接入前，按资源来源、匿名块号、代次、提交号分别统计客体比较量、主机比较量、提交线程时间和完成等待。需要证明总耗时减少，并排除旧数据、黑闪和资源回收异常。新分配可共享这一结果不能单独解释科学型计算器的长等待。

## 4. 复现

从项目根目录使用 Android NDK 编译。探针要求一个可用的 Vulkan 物理设备，按三个模式独立运行。输出的 `roundtrip=pass` 表示数据验证成功，只有能力位或无错误退出不算通过。

```sh
compiler="$ANDROID_NDK/toolchains/llvm/prebuilt/darwin-x86_64/bin/aarch64-linux-android30-clang++"
mkdir -p build/android
"$compiler" -std=c++17 -O2 -static-libstdc++ -Wall -Wextra -Werror \
  -Wno-missing-field-initializers gpu/tests/shared-buffer.cpp -lvulkan -landroid \
  -o build/android/shared-buffer
```

将生成的文件置于已授权测试设备的独立临时目录，依次运行 `./shared-buffer`、`./shared-buffer --blob`、`./shared-buffer --export`，结束后清理该目录。无需启动或更换 iDroid。此次本地输出位于 `work/next/s11/stall/series/ab/layers/sharing/s11-shared-probe.out`，累计值取自 `work/next/s11/stall/probe/incident/stopped.log` 的末次统计。
