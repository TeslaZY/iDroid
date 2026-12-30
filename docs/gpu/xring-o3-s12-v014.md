# 玄戒 O3 · S12 迁移到 v0.14.0

本轮基线为 `xring-o3-mi-pad-v0.14.0` 的 `beb1d07370b2ae5c5c3f03ba5e750b99566e72a1`，首阶段候选为 `cd45bf26d35b5bb07e02538c1ab0e1fabf1a7564`。旧 S12 保留在 `xring-o3-s12` 的 `aa9385f4`。

## 已保留的日用路径

| 优化 | v0.14.0 中的实现 |
| --- | --- |
| WindowServer 显示页复用 | [macos.go](../../tools/fwprep/macos.go) 为缺省偏好设置 `CAEnableIOSurfaceCompression=false`，保留显式设置和 `chip-id=0x8103`。旧客体需核对实际偏好。 |
| 事件无关帧的队列保护 | [iokit.cpp](../../kernel/iokit.cpp) 在交换队列只有一张可替换帧时，给显示线程至多一个刷新周期。带事件依赖的帧继续按顺序处理。 |
| O3 原厂 Vulkan 的 Reader 路径，内屏动态刷新和 HiDPI | [Gpu.java](../../app/src/dev/idroid/panel/Gpu.java) 保留 O3 macOS 系统驱动的 Reader 选择。Android 显示与客体启动设置沿用 v0.14.0。 |
| Mali 图像内存池与 BGRA 布局保护 | [metal2vulkan 补丁序列](../../gpu/patches/metal2vulkan/series) 整体保留。池使用新版按深度和颜色分配、256 字节取整及内存计量。原图与惰性快照配对、BGRA 加载与裁剪保护也继续生效。 |
| 私有 IOSurface 写回同步 | [reims-vgpu 补丁序列](../../gpu/patches/reims-vgpu/series) 保留跨进程依赖。客体和宿主沿用 v0.14.0 的能力位 36，上游 PipelineAwait 使用能力位 29。 |

## 首阶段提交调度

旧 S12 模式 11 会在 `wait_ahead()` 能立即结束时保留当前线程的编码名额。新版按提交段的预估执行时间、dispatch 数量和在途时间决定是否继续。本次从新版 `Ahead` 抽出一个共用判定，先用非阻塞锁查询。锁忙或需要等待时仍调用原等待路径，保持持续等待、取消和错误处理。候选只启用这个调度改动。

局部回填和模式 8、10 的候选识别依赖资源读取许可，仍处于迁移阶段。新版 `Dealt` 区分起始分段与后续段，还可能由 `Recording` 预先编码前缀。旧的 split planner 和资源许可必须覆盖已编码的前缀、IOSurface 回填与新版图像对象的代次。直接重放旧宿主改动在 14 个文件产生冲突，涉及资源映射、缓存写回、命令分段和完成回调。旧版独立图像内存池的实现也与新版分配器重叠。迁移中的 Metal 几何分析已能在新 Vulkan 运行时通过编译，完整证明和生产接入待验证。Tile Shader 支持保持关闭，旧实验代码保存在原 S12 分支。

## 验证和性能口径

- 两套源码从锁定提交重放后，与实际构建树一致。Android arm64 GPU 库编译通过。候选 APK 和日用 APK 证书一致，16 KiB 对齐验证通过。逐文件比较仅 GPU 宿主库和构建修订记录有变化。
- Mac Vulkan 的命令、队列和拆分回归中，首阶段候选 215 项通过，1 项视频唤醒状态测试在批量运行时失败。基线对照也出现同一失败，两版单独运行该测试均通过。
- 旧 S12 模式 8／10 的科学型计算器实显均值为 25.50／26.33 FPS，P95 同为 50.01 ms。相同旧包的 Safari 静态页是 82.92／92.25 FPS。旧模式 11 未做真机测量。这些数字属于旧包。

## M367FC 真机对照

A 为 v0.14.0 日用基线，B 为仅更换调度库的首阶段候选。两版在同一台 M367FC、同一个 macOS 副本上启动。内屏 3408×2272（1704×1136 HiDPI），客体请求 120 Hz，HyperOS 动态选档，实际走原厂 Mali Vulkan 和 AImageReader。两场景都保留两层 Finder 背景，科学型计算器前台时 Safari 空白页仍在下层。每次先重放 4 秒预热，再以同一台平板本地生成的 120 Hz 指针轨迹拖动 18 秒，统计中间 16 秒的 SurfaceFlinger 实际呈现。

| 场景 | A 实显 FPS | B 实显 FPS | A → B P95 帧间隔 | A → B SurfaceFlinger 报告的刷新档位 |
| --- | ---: | ---: | --- | --- |
| Safari 空白页拖窗 | 101.19 | 104.25 | 16.68 → 16.67 ms | 120 Hz → 120 Hz |
| 科学型计算器拖窗 | 27.88 | 25.44 | 50.01 → 50.01 ms | 60 Hz → 60／120 Hz |

两轮实时 GPU 温度读数为 44.38～48.88 °C，热状态均为 0。GPU 宿主日志没有设备丢失记录，采样前后截图未见黑块。短测的离散截图无法排除瞬时黑闪。Safari 在这一轮均值增加约 3%，P95 基本相同。科学型计算器少了 39 个呈现帧，P95 仍约 50 ms。刷新档位、缓存热度和固定先 A 后 B 的顺序限制了因果判断，这组数据不足以支持将快速判定设为日用默认优化。

MacBook 上原生拖动科学型计算器流畅，是后续诊断的对照场景。旧客体栈曾在 `prepare_destination_ → set_surface → finish → waitUntilCompleted` 处确认等待第二笔提交。这里缩短的是 reims-vgpu 的线程交接，首次提交前 CPU 准备、Metal 渲染段拆分和纹理依赖仍可能决定关键路径。本机 macOS 27.3 上实查 M4 Max，`supportsFamily(.apple3)` 为 true。v0.14.0 的 `cap_apple_families` 在缺少 Apple7 所需能力时对 Apple 家族返回 false，当前 Tile Pipeline 和 Imageblock 仍在兼容层待实现列表里。已有调用关系研究把 Apple3 答复列为周期性完成分支的条件之一。这个能力差异可用于解释为什么两边可能选择不同的合成路径。原生拖窗的实际回调和渲染段数量本轮未采集。

测试包与采样摘要的原目录 `work/next/s12-v014/` 收在本机 `work/archives/xring-o3-s12/s12-v014.tar.zst`。A/B 均在临时副本上运行，已用 SHA-256 和目录 inode 核对恢复到开测的 KeyADB2 APK 和原 macOS 客体。

## 日用源码迁移

已把 v0.14.0 实验分支中的调度、裁剪边界、arm64 回包测试和模式 8 源码迁到日用分支。调度快路径沿用开测前 KeyADB3-Icon 包的行为，模式 8 仍需显式设置 `IDROID_MODE8_GEOMETRY=1`。旧 S12 代码保存在 `archive/xring-o3-s12-pre-v014`，完整试验材料的索引在本机 `work/archives/xring-o3-s12/README.md`。
