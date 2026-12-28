<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# S12 首笔合成命令前的 CPU 时间与周期性完成等待

**结论。** 现有证据支持两个独立的性能问题。首笔创建前的长尾主要出现在主线程最后一次可观测唤醒之前。第二笔后的强制同步来自 QuartzCore 调用 `finish` 的路径。现有的 Metal 设备族判断无法通过补齐一项查询合法地改变。保留真实能力和所有完成等待。

2026-12-28 在 Mac 复算已有数据，未接入平板。分析基准为 [TP4 的 S12 记录](xring-o3-s12-critical-spans.md)，主机源码为实验分支 `a82b86f8` 加下述两份补丁。没有新 APK、真机帧率或黑闪验收结论。

## 一、同一批 20 个周期里，8.06 ms 用在哪里

[分析工具](../../gpu/perf/critical_spans.py)以 WindowServer 主线程上一次唤醒 display-swap 为起点，以客体事件 1（首个命令对象初始化后）为终点。按同一线程的睡眠切出和之后的首次唤醒分段。抢占和重复唤醒不计。MB 有 18 个周期观察到这种唤醒，另 2 个周期没有，以起点为分界，将全部 CPU 时间计入后段。只看有唤醒的 18 个周期，前后两段分别为 4.744、3.473 ms。

以下用创建前的经过时间排序，各取首尾五个周期。各行单位为毫秒，唤醒次数除外。

| 项目 | 20 个均值 | 较快 5 个 | 较慢 5 个 |
|---|---:|---:|---:|
| 首笔创建前经过 | 10.737 | 7.141 | 16.081 |
| 其中主线程运行 | 8.060 | 6.424 | 10.376 |
| 最后唤醒前运行 | 4.269 | 2.850 | 7.418 |
| 最后唤醒后运行 | 3.791 | 3.574 | 2.958 |
| 已可运行、尚未调度 | 0.757 | 0.214 | 1.776 |
| 其他离开 CPU 的时间 | 1.920 | 0.503 | 3.929 |
| 观察到的睡眠唤醒次数 | 2.35 | 1.20 | 5.20 |
| 同周期第二笔完成等待 | 23.366 | 22.234 | 22.512 |

较慢组创建前多用 8.94 ms，其中主线程多运行 3.95 ms，调度和其他离开 CPU 的时间多出 4.99 ms。最后一次唤醒之后的执行时间反而少了 0.62 ms。另一份只观测的 MCheck 记录也有类似趋势，首尾各四周期最后唤醒前 CPU 从 2.10 增至 7.70 ms。这是按区间分组的结果，唤醒次数和耗时可能互相影响，无法据此认定某个线程发出了多余消息。

首笔创建后至等待入口，主线程另运行 5.937 ms。完成等待内只运行 0.051 ms，返回至下一次唤醒显示线程另运行 2.081 ms。**等待以外的主线程执行合计 16.078 ms，10/20 周期超过 16.67 ms。** 原周期直接减去等待，剩余经过时间平均 23.097 ms，19/20 超过 16.67 ms。两种口径分别是 CPU 占用与墙钟时间。真正并行后提交次数、GPU 队列及 CPU 工作量都可能变化，不能用相减结果预测帧率。

## 二、函数级证据的适用范围

MB 留下了调度、命令、GPU 和分段时序，但没有主线程栈。旧 S11 的 CPUcheck、BasicCheck 有 simpleperf 用户态栈，两份命令探针文件的计数均为零。两批数据不能按时间或序号互配。

单独处理旧栈。每个周期以首次采到 OGL 的 render、Renderer::render、MetalContext::draw 或 RgfxCmdBuffer、RgfxCommandQueue 的最早时刻为终点。只保留在此之前采到 `Update::add_context` 的周期。科学型为 105/105，基本型为 388/390。按 1,800 Hz 和各自有效周期数折算，归类互斥，递归调用每次采样计一次。下表**不能直接拆分上面的 8.060 ms**。

| 旧采样的调用路径 | 科学型 ms/周期 | 基本型 ms/周期 |
|---|---:|---:|
| add_context 内含 prepare_layer0 | 1.439 | 0.965 |
| add_context 内含 prepare_layer | 0.995 | 0.451 |
| add_context 内其余 | 0.185 | 0.093 |
| Gestures 模块在栈上 | 1.037 | 0.643 |
| 栈顶为 spin_for_change | 0.804 | 1.221 |
| 其他 ikernel 栈顶 | 0.460 | 0.213 |
| 其他已解析的 CA 调用 | 0.709 | 0.444 |
| 未分到以上组 | 3.783 | 2.093 |

科学型的图层准备比基本型平均多约 1.11 ms。科学型 152 个自旋样本均包含 `ipc::mach_msg`，对应 [Mach 接收](../../kernel/ipc.cpp)和[共享内存等待](../../kernel/shm.cpp)。基本型的自旋开销更大，不支持把自旋当作科学型特有的阻塞源。科学型手势样本折算 1.037 ms 中有 0.921 ms 位于上述历史区间最后唤醒之前。应进一步核对输入和窗口管理通信与图层更新之间的关系，保留未分类样本。首次采到函数的时间并不等于真实调用入口。

## 三、为什么第二笔触发 finish

QuartzCore 不在开源树内。以下来自本地历史提交 `d3467e87` 中的同固件行为记录、8 条调用栈和当前公开兼容层源码。

1. 目标准备成功时递增的是上下文计数。满足状态条件的目标切换先检查非零的完成间隔，再检查普通提交间隔。当前路径的普通间隔为 64，完成间隔启用时为 128。到 128 这类共同倍数时优先执行 `finish`。计数可重置，不能将纹理数、附件数、渲染段数或队列容量直接取模。
2. 旧样本 8/8 命中 `draw → prepare_destination_ → set_surface → finish → waitUntilCompleted`。MB 的 20 个完整周期都在等第二笔，第三笔均在返回后才创建。该批未记录 QuartzCore 内部计数，未把 20 次都归为某一内部返回位置。
3. 旧的 `new_metal_context` 路径在一个上下文整数不大于 3 且 Apple3 查询为否时写入 128。现场没有抓到该字段的值。若将来可以真实提供整组能力，可能避开这个初始化分支，仍不能保证其他路径不会调用 `finish`。
4. 客体 `RgfxMetalDevice.mm` 在 arm64 上启用 Apple 纹理规则。macOS 的 `supportsFamily:` 查 `RgfxCaps.cpp` 的主机表，不走 iPhone 覆盖。主机 `graphics/device_info.rs::cap_apple_families` 要求平台原本支持且到 Apple7 的全部前置项都已接通。这是项目对 macOS 的兼容策略。仅把 Apple3 查询改为真会破坏这一约束。
5. 当前表还有 13 项未列为完备。Apple4 至 Apple5 缺 tile pipeline、imageblock 和非方形图块调度。Apple6 缺稀疏纹理、驻留集合、着色器日志和验证、光线追踪、函数指针、动态库。Apple7 缺颜色附件映射、纹理视图池及 Metal 4。部分接口已有实现。对支持该系列的模拟平台，穷举缺项的 8,192 个组合，只有全部补齐才保留 Apple3。平台回答否或未知时，过滤器不会提升它。该实验只测试布尔条件，不能证明实际 GPU 支持上述功能。
6. 当前 `RgfxMetalDevice+Unsupported.mm` 不创建 tile pipeline。客体可编码图块调度，`rt_platform/render.rs` 对三种 `DispatchThreadsPerTile` 请求均返回 `Unbuilt`。计算内核的显式 imageblock 用例在 Mac Vulkan 上能运行，但其内存查询与普通渲染管线规则不同。只实现普通管线的长度查询不能让 tile 工作实际执行。

## 四、主机验证的最小修复

- [设备族回归测试](../../gpu/patches/reims-vgpu/Test-Apple-family-prerequisites-in-arm64-device-repl.patch)检查 arm64 能进行帧缓冲读取时是否仍正确区分图块能力，并逐项去掉 Apple7 及以前的前置能力。只增加测试。
- [渲染管线长度查询](../../gpu/patches/reims-vgpu/Answer-render-imageblock-sizes-from-reflection.patch)使用已有管线反射记录、实际发送的采样数、宽和高。未收到反射、创建被拒绝、无片元阶段、无适用纹理规则时保留零值。维度与溢出按运行库的饱和运算处理。没有增加 IPC，没有修改 Apple 设备族表，没有改动计算内核和等待生命周期。

Mac 原生 M4 Max 的 3 种格式、3 种采样数、5 种尺寸共 45 组与公式一致。复用旧日志的 24 组附件和采样参数，以合成片元函数分别写全部、只写第一项或不写颜色，三种情况各 24/24 一致。无片元函数时 24 组均应回答 0，初版公式在 23 组有颜色附件的管线上高估，已加入回归用例。该对照没有重放客体着色器。日志中的 sample length 是管线创建时记录的值，不能证明 QuartzCore 曾经调用长度查询。

Mac 端测试通过。设备能力 19 项，Vulkan 5 项，客体长度查询 439 项检查，等待语义 31 项检查，协议成员审计 1,848 项无失败，离线分析 106 项通过。本机缺少 Xcode 的独立 Metal 离线工具组件，未运行完整着色器套件。原生参考使用系统运行时编译，客体检查使用测试环注入管线反射。没有将这两者当成平板验收。

下一步最能区分原因的是同一次科学型和基本型拖动中，同时保留主线程栈与首笔创建标记，按调度时钟校准后只核对最后一次睡眠前的事件处理和唤醒后的图层准备。设备族方向先验证 tile 管线创建、图块内读写、边缘图块和跨阶段可见性，保持未实现项为否。

## 本机复核

需保留本机记录并使用带 Perfetto 模块的 Python。以下命令只读日志。

```sh
export PYTHONPATH="$PWD/gpu/perf:$PWD/work/next/s7r-reader-study/perf"
d=work/next/s12/detail
python3 gpu/perf/critical_spans.py "$d/index-pad4/raw/MB"
python3 gpu/perf/critical_spans.py "$d/index-pad4/raw/MCheck"
python3 -m unittest discover -s gpu/perf -p test_critical_spans.py
(cd "$d/tp4-windowserver" && shasum -a 256 -c evidence.sha256)
git show d3467e87:docs/gpu/xring-o3-calculator-wake.md
```
