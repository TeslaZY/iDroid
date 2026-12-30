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
- 真机需固定内屏 1704×1136 HiDPI、动态 120 Hz 和原厂 Vulkan Reader，按同一轨迹对照 Safari 与双 Finder 背景下的科学型计算器。记录 SurfaceFlinger 实显、P95、热状态、黑闪与设备丢失。实测前以原 APK 校验值确定恢复目标。
