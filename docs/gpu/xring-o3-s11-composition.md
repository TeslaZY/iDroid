<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# S11 科学型计算器的重复合成与首笔命令准备

后续进展见 [Mali 离屏 A/B 与计算器主线程采样](xring-o3-s11-seed-ab.md)和[同周期的两笔提交、回收阻塞与 Mac 离屏对照](xring-o3-s11-compositor-path.md)。下文保留候选版上机前的分析。

本轮离线复算 [S11-CB 的诊断记录](xring-o3-s11-causes.md)，包括 20 个科学型周期和 73 个基本型周期。原包、客体数据和显示配置未变。当前工作区增加了一项只针对完整 BGRA 回填的候选优化，以及两项 Metal 测试改动。**没有用候选版测过平板，不能报告帧率提升或黑闪验收通过。**

## 1. 第一笔 GPU 工作增加在哪里

按同一进程、队列、显示纹理对象分组。只对比两笔 GPU 报告区间都有频率前值且全段维持 238.74 MHz 的周期。分组内选择加载次数最少、目标数最少、序号最大的首笔作参考。不同周期的序号不能当作同一帧的发布与完成。

| 首笔中第零颜色附件对显示页的 LOAD + STORE 声明 | 周期数 | 首笔 GPU 均值 | 第二笔 GPU 均值 | 首笔与参考相同的尾部目标数 |
| --- | ---: | ---: | ---: | ---: |
| 4 | 6 | 6.441 ms | 12.764 ms | 64 |
| 8 | 2 | 12.643 ms | 12.647 ms | 64 |
| 12 | 1 | 19.356 ms | 12.612 ms | 64 |

相同尾部仅比较顺序、是否为该显示页、宽高和格式。没有比较渲染状态、几何、采样参数或像素。参考组有两张交替的显示纹理，分别对齐 1202 和 1205。按相同纹理比较 1205 和 1211，第一笔从 6.455 增到 19.356 ms，第二笔从 12.816 降到 12.612 ms。两次首笔都绑定了 48 个不同 A8 对象，**新增的 38 条目标记录在共同尾部之前**，额外工作不宜归因于 A8 图标数量。

| 首笔序号 | 目标记录总数 | 共同尾部之前的目标记录 | 同对象下次写入前有读取或绑定记录 | 无此记录，下一次为 LOAD | 无此记录，下一次为 CLEAR |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1205 | 64 | 0 | 0 | 0 | 0 |
| 1223 | 77 | 13 | 11 | 2 | 0 |
| 1226 | 79 | 15 | 13 | 2 | 0 |
| 1211 | 102 | 38 | 32 | 3 | 3 |

1211 的额外 8 次显示页声明中，6 次之后出现了同对象的读取或绑定记录，2 次后面接 LOAD。表中最后 3 次 CLEAR 前的目标都是 64×64。探针只看到同一命令缓冲区内的显式对象，没有排除别名、间接访问和其他副作用。保留全部客体绘制和提交。

还有一条反例。仅要求第一笔同频时，1214 只有 11 次显示页声明，GPU 却用了 20.218 ms，比 12 次更慢。第二笔频率不满足上表条件。这说明不能按声明次数推算每次固定耗时，也不能把 12.901 ms 全算成整屏复制。报告区间使用运行时提供的 GPU 时间，分段空隙与执行时长的区别见[原始计时说明](xring-o3-s11-causes.md)。

### 有明确代码依据的候选改动

[metal2vulkan 补丁](../../gpu/patches/metal2vulkan/Avoid-a-second-BGRA-load-under-a-full-seed-draw.patch)只沿已有的 `SeparateBgraLoad` 路径生效。原先 `render_encoder.rs::stage_preload` 先将旧像素保存到当次快照。随后 Vulkan 在初次开始渲染时仍要求 LOAD，紧接着 `draw_preload` 用快照绘制无混合的 RGBA 全覆盖三角形。这个特定条件下，原生加载的内容在应用绘制前已被替代。

- 快照、屏障和回填全部保留。只在单个 BGRA8Unorm、单采样、GENERAL 布局、LOAD + STORE 且请求区、对齐区、帧缓冲区与附件全幅一致时，用加载操作为 DONT_CARE 的兼容渲染通道开始。没有按分辨率或应用名判断。
- 缓存只保留 Vulkan 渲染通道对象。每次重新检查面积，避免同一个缓存对象先用于整屏，后用于小区域。沿用记录锁和原通道的持有期。局部更新、仅清除、未完成快照、恢复被中断的渲染都不使用这个替代加载。
- 现有 `M2V_TRACE_PASSES` 采样会在对应记录中添加 `^D:x:y:宽x高` 或 `^L:x:y:宽x高`。D 表示实际选用替代加载，L 表示回填仍保留 LOAD。无标记不能计为命中。标记随现有计时输出，没有新增提交或像素读回。
- 节省的是一次 Vulkan 逻辑加载请求。原厂驱动可能已消除这笔读，现有记录也未给出完整覆盖的比例。若后续观测不到 D，或 D 没有降低同频耗时，就停止这条优化。保留整套原始抗黑闪策略。

## 2. 首笔命令对象出现前的 15.55 ms

起点是 WindowServer 主线程唤醒 display-swap，终点是取得队列槽位并分配命令编号后的事件 40。含上一周期收尾与下一周期准备。表内时间互斥，按调度记录拆分。睡眠只列出最后唤醒方，不指认具体 API。

| 平均时间 | 科学型 | 基本型 |
| --- | ---: | ---: |
| 主线程在 CPU 上运行 | 11.895 ms | 6.820 ms |
| 已就绪，等 CPU | 1.339 ms | 0.241 ms |
| 等 WindowServer 同进程工作线程唤醒 | 0.823 ms | 2.687 ms |
| 等 WindowManager 唤醒 | 0.783 ms | 1.361 ms |
| 等计算器进程唤醒 | 0.469 ms | 0.130 ms |
| 等 GPU 客户端线程直接唤醒 | 0.000 ms | 0.000 ms |
| 其他或不能归类 | 0.244 ms | 0.119 ms |
| 首笔前总计 | **15.553 ms** | **11.358 ms** |

科学型多出 4.195 ms，其中主线程运行增加 5.075 ms，就绪等待增加 1.098 ms，睡眠和未归类部分合计减少约 1.978 ms。各分项独立四舍五入。主线程运行包括代客体执行的内核工作，无法从调度事件直接分出 QuartzCore 的函数时间。

再用两种彼此独立的边界检查同一段时间，以下数字不要加回上表。

1. **上一笔完成。** 用同一队列的前一序号关联 CB_COMPLETE 到达和完成等待者通知后的标记。科学型 10/20 在前一笔完成回执到达前就创建了下一笔，11/20 在前一笔完成等待者通知结束前创建。基本型两项均为 67/73。科学型主线程在回执前运行 9.429 ms，回执后运行 2.465 ms。可排除每周期都在此处等待上一笔回执的解释，仍可能存在个别依赖。
2. **最后一次观测到的唤醒。** 从该唤醒到创建首笔，科学型经过 5.951 ms、主线程运行 5.317 ms，基本型分别为 2.593 和 2.560 ms。区间内没有唤醒时整段计入尾段，两组各一次。两组主线程执行差的约 54% 落在这个尾段。下一次如需精确归因，优先在这段对主线程做低频运行栈采样，并保留零唤醒对照。

1205 至 1211 的单例变化和均值有区别。首笔前时间从 12.616 增至 17.777 ms。主线程执行从 10.355 增到 11.921 ms，就绪等待从 1.904 降至 0.737 ms，其他时间从 0.358 增到 5.119 ms。后者有 2.573 ms 由计算器唤醒结束。只分析这一对会夸大唤醒等待在所有周期中的贡献。

## 3. Metal 能力的长期路径

`RgfxMetalDevice::supportsFamily:` 最终使用 `graphics/device_info.rs::cap_apple_families` 收窄过的能力。S11 的 Mac 设备要求覆盖到首个 Mac Apple 家族 Apple7。按 `APPLE_PIECES` 与 `WIRED` 相减，还有 13 项尚未列为完整支持。它们中已有部分实现。

| 层级 | 待补齐或验证 |
| --- | --- |
| Apple4 | TilePipelines、Imageblocks |
| Apple5 | NonsquareTileDispatch |
| Apple6 | SparseTextures、ResidencySets、ShaderLogging、ShaderValidation、RayTracing、FunctionPointers、DynamicLibraries |
| Apple7 | ColorAttachmentMapping、TextureViewPools、Metal4 |

本轮把[逐一移除能力的测试](../../gpu/patches/reims-vgpu/Test-every-prerequisite-for-Apple-GPU-families.patch)从 3 个示例扩成 Apple7 及以前的每项前置能力，并加入[资源驻留与队列生命周期的独立测试入口](../../gpu/patches/reims-vgpu/Run-residency-and-queue-lifetime-tests-together.patch)。未修改对客体的能力回答。

在原生 arm64 Mac 上执行 `guest/bundle` 的 `make ARCH=arm64 build/shell_tests` 和 `build/shell_tests --residency`。测试通过 CoreVideo 创建 IOSurface，使用测试控制环读取提交的 SURFACE_USE。新增用例把同一共享块的读视图和可写纹理分别放在队列和命令缓冲区的集合里。两种登记顺序都只产生一条使用记录，且保留写标志。提交前移除写入者仍为可写，集合提交后变为只读。沙箱内无法创建 CoreVideo 表面，最终结果来自原生 Mac。这个测试没有执行平板 Vulkan 或跨进程写回。

下一步验证跨进程写回及完成后移除，确认驻留集合的全部对外契约。随后独立验证 tile pipeline 建立、imageblock 内存布局、读写和边缘非方形调度，再考虑改变能力表。完整条件满足后仍需同固件对照调用栈和每周期提交数，确认 `set_surface → finish → waitUntilCompleted` 是否消失。不能通过跳过完成回调或提前释放资源来缩短这段等待。

## 复核和验收界限

本轮没有操作平板。两个完整补丁序列从各自 `refs/idroid/base` 逐个应用，得到的源码树与测试副本一致。metal2vulkan 共 114 个补丁，reims-vgpu 共 60 个。Android arm64 运行时编译通过。运行时主机测试 439 通过、2 忽略、1 失败。失败项 `one_path` 的源文件、命中内容及规则与原版 10 处相同。新增 4 项测试全部通过。设备能力 18 项、Mac arm64 驻留、队列与 IOSurface 973 项检查及等待 31 项检查通过。Python 性能工具 66 项通过。

在仓库根目录使用包含 Perfetto Python 模块的解释器可复算。若输出目录尚不存在，先用下方命令创建。CSV 保留在本地，未上传原始日志。

```sh
mkdir -p work/next/s11/stall/series
for scene in Science Basic
do
    python3 -B gpu/perf/composition_cycles.py --uid 10274 "work/next/s11/stall/probe/$scene" > "work/next/s11/stall/series/$scene.csv"
done
python3 -B -m unittest discover -s gpu/perf -p 'test_*.py'
```

下一轮只需同一套内屏布局、动态 120 Hz、1704×1136 HiDPI、相同拖窗轨迹。先验证 D 命中和像素完整性，再比较同频第一笔、第二笔、实显 FPS 与 P95。无收益、黑块、闪烁或设备丢失均不纳入日用版。
