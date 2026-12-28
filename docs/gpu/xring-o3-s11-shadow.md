<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# S11 计算器拖窗的图层准备与内存副本同步

本轮只分析[上次留存的两段主线程记录](xring-o3-s11-seed-ab.md)，在 Mac 上验证候选代码。平板保留 S11 RC1，未更换 APK，未调整 Reader、动态 120 Hz、1704×1136 HiDPI 或视觉效果。原包与取证清单中的 67 项文件校验通过。

**结论**　图层准备有两个不同的递归入口，现有记录无法证明同一图层在输入完全相同的条件下被重复处理。普通无拷贝缓冲区的副本同步确实可能二次扫描已知相同的字节。已消除这一处重复扫描。原记录的热点集中在首轮比较，尚未证实新补丁能明显改善拖窗。

## 1. 图层准备在做什么

科学型和基本型各拖动 6 秒，每秒 120 次输入。按 WindowServer 主线程唤醒 display-swap 的相邻时间划分 105 和 390 个完整周期。每个周期可能有多笔命令。主线程用户态按 1,800 Hz 采样，以下估算为样本数除以采样率和周期数。一次采样中同一递归函数只计一次。两个场景的实际呈现帧数分别是 105 和 393。

所有命中 `Update::add_context` 的栈中，它自身均只出现一次。按栈中是否包含下列两个子调用划分，二者没有同时出现在一个样本中。各自对应 `add_context` 内不同且稳定的返回位置。

| 同一周期内的主线程开销 | 科学型样本 | 基本型样本 | 科学型 ms | 基本型 ms | 差值 ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| A · `prepare_layer0`，含 `prepare_sublayer0` | 272 | 691 | 1.439 | 0.984 | +0.455 |
| B · `prepare_layer` | 188 | 326 | 0.995 | 0.464 | +0.530 |
| 其余 `add_context` 栈 | 35 | 66 | 0.185 | 0.094 | +0.091 |
| 合计 | 495 | 1,083 | 2.619 | 1.543 | +1.076 |

- A 中，科学型 272 个、基本型 672 个栈含 `prepare_sublayer0`。都能看到 `prepare_layer0` 调入子层的关系。典型子调用包括 `layer_node`、`prepare_punchout`、`delete_node` 和 `update_frame_transform`。按含子层的栈统计，递归深度中位数分别为 15、16，最大值均为 43。深度不能衡量兄弟节点数量。
- B 中能看到 `map_bounds`、`FilterOp::apply_filter`、`add_background_filters_` 和蒙版相关调用。即使窗口自身内容不变，平移也可能改变其屏幕边界、遮挡和背景滤镜的输入。只按窗口纹理版本复用整个子树会遗漏这些变化。
- 两个入口会交替出现。只取一个周期内恰好采到四个 A/B 样本的子集，科学型 10/21、基本型 3/49 出现 ABAB 或 BABA。样本量小，采样间有未观测操作，这一现象只说明两类工作交错。记录缺少上下文、节点和内容代次，无法由栈地址推导访问了同一对象几次。
- 后面的 `prepare_layers_roi` 另有 347、580 个样本，分别有 165、266 个已经进入 reims。它与图层准备应分开统计。上一轮的 5.317 ms 来自另一段带命令序号的记录，不能用本轮样本直接相减。

QuartzCore 的内部实现不在 iDroid 源码中。上述分工依赖符号化栈和调用顺序，不能据此跳过任一遍历。即使能证明局部内容相同，仍需分别验证父级变换、裁剪及遮挡、蒙版、滤镜输入覆盖区和背景写入代次，才能判断最终结果是否可复用。

## 2. 背景模糊为什么会引出比较

科学型 231 个栈顶位于 `RgfxMemoryShadow::unchanged` 的样本中，210 个来自下列路径，分布于 67 个周期，折合每周期约 1.111 ms。基本型 163 个比较样本里没有采到该路径。科学型 301 个模糊样本已包含这 210 个，不能重复相加。

```text
capture_backdrop → create_variable_blur_mip_surface → draw_elements → draw
  → prepare_destination_ → set_surface → flush
  → commitAndWaitUntilSubmitted → commit → rgfxShadowsSyncIn
  → syncIn → merge → unchanged
```

目标切换触发提交时，同步对象来自待提交的整笔缓冲区。栈能说明谁触发了提交，无法确定被比较的内存属于新模糊目标、前一目标或其他绑定。特别是 `RgfxMemoryShadow` 代表普通缓冲区的副本，和 IOSurface 使用的 `RgfxSurfaceShadow` 分开维护。

以下路径相对于应用补丁后的 reims-vgpu 的 `guest/bundle/src/`。

1. `RgfxMetalDevice.mm` 的 `setPagesBlockSource` 要求客体接口返回 `kRgfxKextFeaturePagesBlock` 且主机协商出 `RGFX_FEATURE_PAGES_BUFFERS`。S11 的 [gpu-host.cpp](../../gpu/host/gpu-host.cpp#L2239) 没有返回前一项。IOSurface 页共享和共享池有各自的能力位。仅打开一个位无法提供正确的页映射、生命周期和写回语义。
2. `RgfxBuffer.mm` 的 `bufferOverBytes` 优先用已有共享区域。外部非空地址不能直接映射时，才可能在 slab 中构造 `RgfxMemoryShadow`。可写映射用原内存、GPU 副本和最后达成一致的字节三者合并。只读映射每次提交整段拷入，丢弃 GPU 对其副本的写入，不经过此次比较。
3. `rgfxShadowOf` 将纹理视图追至根缓冲区。`RgfxCommandObjects.mm` 的 `rgfxNoteShadowAs` 记录读、写和绑定。`RgfxIOSurface.mm` 中的 `noteResident` 还会记录间接使用。`RgfxEncoder::noteShadowUse` 合并相邻记录，`RgfxMemoryShadow.hpp` 的 `rgfxShadowsSyncIn` 再按副本指针排序去重并合并写标记。每次调用对同一个副本只做一次 `syncIn`，不同副本即使指向同一原地址也可能有不同的已同步内容。
4. `RgfxCommandObjects.mm` 的 `commit` 在发布命令前同步原内存，可能写入的副本在完成时经 `rgfxShadowsWriteBack` 反向合并。CPU 可以直接通过原指针写入。上次比较相同、着色器只读、没有收到 `didModifyRange`、目标尺寸不变，均不足以跳过下次提交的比较。

### 与周期性长等待的关系

按 [stall_windows.py](../../gpu/perf/stall_windows.py#L122) 的标准，要求一次连续睡眠至少 8 ms，能追到 `m2v-complete → gpu-service → client → ws → ws → 主线程` 的完整唤醒链。科学型 81 个周期各有一次，等待中位数 26.984 ms。基本型没有满足全部条件的记录。

在这 81 个周期里，377 个 `add_context` 样本和 159 个模糊路径的比较样本都早于该次睡眠。51 个采到模糊比较的周期等待中位数 29.131 ms，另 30 个没有采到的周期也有 25.305 ms。采样未命中不能证明没有执行。提交前的 CPU 比较和[等待完成的 finish 路径](xring-o3-s11-causes.md)发生在不同区间，二者可能都受合成工作量影响。不能用组间差异推算删掉比较的收益。

## 3. 可以安全省掉的工作

[候选补丁](../../gpu/patches/reims-vgpu/racehorse-Skip-verified-prefixes-in-memory-shadow-me.patch) 只改一次加锁合并内部的比较起点。原来每 4096 字节作一块，ARM64 NEON 每 256 字节检查一次。有差异便返回失败，标量合并从块首再次读取。若只有块尾最后一个字节变化，前 3840 字节就检查了两遍。

现在 `matchingPrefix` 只返回当前调用中已证实相同的完整分组长度。对所有这些字节，`from[i] == agreed[i]`，旧标量逻辑也不会改动目标。跳过它们会保留另一侧尚未同步的改动。首个不相同的分组从头合并，后续仍逐字处理，末段按实际长度比较。非 NEON 路径遇到差异仍从块首处理。没有跨提交缓存，也没有改变锁、写回、完成通知或显示路径。

**收益边界**　科学型 235 个 `rgfxShadowsSyncIn` 样本中，231 个栈顶是首轮比较，没有栈顶落在 `merge` 标量回扫的样本。补丁不减少首轮读取量。缺少各缓冲区长度、差异分布和资源代次，无法据此估算桌面 FPS 增益。

### Mac 验证

- 两个方向的回归测试覆盖相同前缀中的待写回字节、同字相邻改动、跨块、完整字、短尾和后续再次改变前缀。原代码和候选各通过 62,299 项序列化检查。逐字节参考实现分别对 NEON 和标量路径验证 34,000 次同步，ASan 和 UBSan 未报告问题。
- arm64、arm64e 客体图形 bundle 编译通过，arm64e 自动释放检查通过。61 个 reims 补丁从固定源顺序应用，所得 Git 树与候选一致。性能分析脚本的 71 项测试通过。
- 合成输入微基准使用同一编译器和 `-Os`，每种模式 4 种长度 × 12 轮，覆盖 64 KiB、1 MiB、4 MiB、16 MiB、未对齐地址和两个方向。每轮随机先后，统计同轮候选用时除以原版用时的中位数。计时包含输入改写。曾尝试每个稀疏变化组之后切回向量扫描，在每 256 字节都变化时耗时增至 1.133 倍，未采用。

| 每个 4096 字节块的输入 | 候选 / 原版 |
| --- | ---: |
| 全相同 | 1.002 |
| 仅首字节变化 | 1.002 |
| 仅偏移 3072 的字节变化 | 0.370 |
| 仅末字节变化 | 0.242 |
| 每 256 字节变化一字节 | 1.003 |
| 整段改写 | 0.981 |

## 4. 下一步取证与本地复算

后续[普通缓冲区真机共享实验](xring-o3-s11-shared-buffer.md)已经验证，M367FC 上普通指针直接导入存在内存类型冲突。由 Vulkan 分配并导出 Android BLOB 可以跨进程交接，适用范围取决于 CPU 指针和 GPU 提交的生命周期。

优先找出扫描总字节最多的普通副本。按提交号、匿名副本编号和代次记录调用来源、长度、首个差异分组、可跳过字节、读写标志与完成写回。只有发现重复扫描的大块并能证明原内存的所有写入受控，才考虑更小的范围或共享映射。图层方向需要补上下文和图层身份、父变换和背景依赖版本，不能以递归栈深度代替对象数量。

本地脚本和原始记录留在忽略目录。复算使用已有 Perfetto Python 环境，在项目根目录运行以下命令。先生成本地中间数据，再读取本次生成的数据。

```sh
export PYTHONPATH="$PWD/gpu/perf:$PWD/work/next/s11/stall/series/ab"
cd work/next/s11/stall/series/ab
python3 layers/query.py
python3 layers/lanes.py
cd layers
for name in summary passes calls sync-stats; do python3 "$name.py"; done
python3 paired.py compare.csv
```
