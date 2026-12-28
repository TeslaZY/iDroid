<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# S11 的 IOSurface 代次与多窗口慢帧

**三条路径都能让内容没有变化的表面重新填充。现有证据不足以把它列为多窗口掉帧的主因。** 旧平板记录中存在表面代次稳定、主机仍交付约 28 FPS 的区间。主机反向测试也确认，跳过持锁期间的发布可能使 GPU 读到旧像素。本轮仅检查源码、运行 Mac 测试和复算旧记录，保留日用同步策略。

## 代次在哪里推进

| 路径 | 必须满足的条件 | 不改像素也能触发的例子 |
| --- | --- | --- |
| [直接授予锁](../../gpu/host/gpu-host.cpp#L4298) | 找到已就绪的块，非只读，既没有待下载的 GPU 内容，也没有未完成的写入 | 拿了写锁，最终没有写 |
| [等待或下载后授予锁](../../gpu/host/gpu-host.cpp#L4349) | 进入慢路径，返回时序列号仍匹配，调用返回成功，且非只读 | 写入者已结束，下载的内容与原来一致，随后 CPU 写回原值 |
| [仍持有写锁时发布](../../gpu/host/gpu-host.cpp#L872) | [创建 Mach 端口](../../kernel/iosurface.cpp#L1539)时表面已交给 GPU、当前进程映射仍有写锁，主机块没有在创建、释放或同步，没有 GPU 脏内容或未完成写入 | 一把写锁下反复发布相同帧，每次发布之间都有读者 |

三个位置都没有比较像素。前两处是同一次锁请求的互斥分支。慢路径中的 `result` 是调用的返回值，代码把设备返回的拒绝状态另行记录。测试只对成功下载、调用中止、替换旧块三种结果作断言，未把所有失败当成下载成功。

[锁与解锁](../../kernel/iosurface.cpp#L1715)分开维护两种状态。写锁申请期间就会通知主机，解锁则修改 IOSurface 的种子。两者不是同一个计数器。只读锁可能触发下载，但不推进 CPU 代次。没有主机缓存块时也没有该块的代次可推进。

另有两个直接调用 [cpu_writes](../../kernel/iosurface.cpp#L1847) 的入口。[显示合成器](../../kernel/iokit.cpp#L3133)只在存在 YCbCr 图层时走 CPU 合成，[缩放器](../../kernel/scaler.cpp#L716)在实际拷贝前通知目标写入。普通 RGB 窗口重叠不足以触发这两条路径。

## 从推进代次到真正回填

客体 `rgfxIOSurfaceNameUses` 按块登记代次。[显示提交](../../gpu/host/gpu-host.cpp#L4729)也会在有缓存块时携带该值。解码器的 `SurfaceCaches::will_hold` 会考虑已经排队的填充，`before_one` 决定读者要不要填，`fill_presented → fill_now` 处理显示路径。首次使用、CPU 代次更新和主机设备写入要分别统计。布局欠缺图像内容时可能仅补新布局。S11 缺少启用解锁后同代重填所需的 `SurfaceSeeds`，见[能力核对](xring-o3-s12-buffer-detail.md#6-进一步的源码和主机验证)。

两次推进之间没有读者时，一个读者看到最新代次即可。已经在排队的同代填充也会被考虑。不能用锁次数、发布次数、绑定次数或代次差乘以表面大小估算总传输量。

## Mac 上的两个独立实验

[C++ 用例](../../tests/host/test_gpu_surface_generation.py)提取 S11 的锁、写锁计数、发布门控与主机处理函数。进程通信、内存映射和设备完成由测试替身提供。第二个实验在 Mac 的 Mesa KosmicKrisp 上调用真实的 Vulkan 缓存和读回路径，用同一序列逐次读取紧密排列的 2048×1536 BGRA 表面，逐字节核对 12 MiB 的缓存结果。两层独立执行，按步骤与代次核对了全部 11 行。没有模拟整套 WindowServer。

| 操作 | 读者看到的代次 | 相邻观测间变化字节 | 本次整块填充 |
| --- | ---: | ---: | ---: |
| 首次读取 | 0 | 0 | 12 MiB |
| 无写锁时创建端口，再读 | 0 | 0 | 0 |
| 只读锁期间创建端口，再解锁 | 0 | 0 | 0 |
| 空闲路径拿写锁，尚未写入 | 1 | 0 | 12 MiB |
| 重复读取 | 1 | 0 | 0 |
| 持锁发布相同内容 | 2 | 0 | 12 MiB |
| 改最后一个字节，再发布 | 3 | 1 | 12 MiB |
| 解锁，再创建端口 | 3 | 0 | 0 |
| 拿写锁并发布，中间不读 | 5 | 0 | 12 MiB |
| 等写入并下载后写回原值 | 6 | 0 | 12 MiB |
| 下载后改第一个字节 | 7 | 1 | 12 MiB |

首次填充是冷启动成本。其余 6 次填充里，4 次内容相同。这是专门构造的边界用例，比例不能当作日常使用命中率。字节数来自解码器的逻辑填充计数，不代表外部显存流量。

**防黑闪反向对照**　在代次 2 和 3 之间，最后一个字节从 `0x63` 改为 `0xE1`。只在测试中让读者继续使用代次 2，GPU 读回旧值 `0x63`，没有新增填充。给出代次 3 后，GPU 读回 `0xE1` 且整张一致。因此不能按表面 ID、锁次数、是否已在同一把锁下发布过来合并发布。该反例证明旧像素风险，不能追溯认定历史黑闪由此引起。

### 时间量级

保持像素不变，每次只读最后 4 B，交替交换复用和推进的先后顺序。三次独立运行，每次预热一对后测 64 对。计时包含缓存准备、提交、等待四字节读回完成。该环境的纯 GPU 时间计数为 0，未用它估算耗时。

| 192 对样本 | 中位数 | P95 |
| --- | ---: | ---: |
| 沿用代次 | 0.225 ms | 0.504 ms |
| 推进代次 | 0.387 ms | 0.762 ms |
| 每对先算差值再统计 | 0.135 ms | 0.487 ms |

166 对中推进代次更慢。先复用和先推进两组的差值中位数分别为 0.132 和 0.140 ms。这是 Mac 上单个缓存块、同步等待的小实验，不能换算为 Mali 的每帧节省。平板实际还可能使用按布局填充、直接映射、延迟提交或多队列并行。

## 对照历史掉帧

[快照分析器](../../gpu/perf/surface_generations.py)要求相邻快照具有相同的 WindowServer 进程与上下文、相同的块创建计数、完整且相同的表面 ID、块偏移、大小和底层页位置。跳过显示层消失、进程切换、计数回退、列表残缺以及跨起点的第一段周期统计。

旧版 230 系列前后台切换日志 `flicker/front/probe1.log` 的第 4559 和 4722 行之间，55 块表面均未推进代次，累计创建数保持 7,291，锁计数保持 193，下载保持 26，WindowServer 唤醒增加 141。排除首条周期统计后，主机在 1.02 秒内向应用交付 29 帧，约 28.43 FPS。只有一段满足这些约束且含完整周期统计，无法推断总体占比。该数值不是 SurfaceFlinger 实显帧率。它排除了这段持续低交付率必须伴随持续 CPU 代次推进的解释，但不排除更早排队的工作、新布局或其他设备写入。

S11 系列最近一次停顿只有一份快照，无法做同样的差分。科学型计算器的[旧记录](xring-o3-s12-buffer-detail.md#1-到底是谁挡住下一笔合成)仍显示 20/20 个完整周期在第二笔提交后等完成。当前应优先核对强制等待之前的两笔 GPU 工作和显示页重复合成。只有能把某个缓存块、实际填充及其完成栅栏对齐到同一个慢周期，才应把这笔时间归给回填。

## 复现

仓库根目录下运行以下命令。最后一条仅用于本机已有的历史日志。

```sh
python3 tests/host/test_gpu_surface_generation.py --trace
python3 -m unittest discover -s tests/host -p 'test_gpu_surface*.py'
python3 -m unittest discover -s gpu/perf -p 'test_*.py'
python3 gpu/perf/surface_generations.py work/repair/o3-gpu-fault-230-2337/flicker/front/probe1.log
```

隔离的 S12 图形源码库 `work/next/s12/src/work/src/reims-vgpu` 保存测试提交 `ec2d6fdb353d54d9b42241d7d8242a6d3d04c25c`，末尾补丁为 `Test-Vulkan-surface-visibility-across-CPU-writes-and.patch`。实验序列共 68 项，核对一致。未加入日用补丁序列。

在该实验库中，配置好项目指定的 Rust nightly 和 Mac Vulkan 驱动后运行以下用例。

```sh
export RVG_COMMITTED_METALLIBS=1
cargo test --release -p reims-vgpu --features testkit --lib s12_cpu_generation_visibility_vulkan -- --nocapture
cargo test --release -p reims-vgpu --features testkit --lib s12_cpu_generation_cost_vulkan -- --ignored --test-threads=1 --nocapture
```

缓存组通过 226 项，另 1 项进程级一次性日志检查独立通过。默认跳过的两个测速用例中，本次新增的代次测速已独立跑了三轮，原有下载测速未跑。C++ 主机测试组通过 5 项，分析脚本通过 98 项。本地 `work/next/s12/detail/cpu-gen/` 中保留 `lock.txt`、`vk.log`、`cost1.log` 到 `cost3.log`，运行 `reconcile.py` 可重新生成 `matched.csv` 并打印计时分布。
