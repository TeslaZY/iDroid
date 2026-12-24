<!-- SPDX-License-Identifier: GPL-3.0-or-later -->
# 玄戒 O3 内屏 HiDPI 120 Hz 修复与实测

小米平板 9 Pro Max（M367FC / yingtian）使用原厂 Mali Vulkan 驱动运行 macOS 27.2.1（26B131）。内屏实际渲染为 3408×2272，对应 macOS 1704×1136 HiDPI。修复后，同一拖窗场景在 60 Hz 下从 33.05 恢复到 60.00 FPS，固定 120 Hz 时连续 66 秒平均实显 116.74 FPS。

## 掉帧原因

[#4098](https://github.com/tiann/iDroid/pull/4098) 补齐了固件中全零的设备树身份字段。在这份 macOS 固件上，`chosen/chip-id` 因此从 0 变为 `0x8103`。真机双向对照把回退定位到了这个字段。

在该设备配置下，QuartzCore 请求压缩显示页 `&BGA`，而 iDroid 的 IOSurface 兼容层提供线性 `BGRA`。格式失配使 WindowServer 反复进入取页流程，额外提交全屏清除并等待完成，然后才提交主合成。逐帧追踪确认了两次提交写入同一显示页。

## 修复方式

保留 `chip-id = 0x8103`，在客体 `/Library/Preferences/com.apple.WindowServer.plist` 中把 `CAEnableIOSurfaceCompression` 设为布尔值 `false`。这样 WindowServer 直接请求线性 BGRA，可以复用显示页。注意文件名中 `WindowServer` 的大小写。

当前分支的 `fwprep` 会填入这项默认值，并保留用户已显式设置的值。设置仅作用于 WindowServer。[实现](../../tools/fwprep/macos.go#L2158) · [提交 650b6f95](https://github.com/TeslaZY/iDroid/commit/650b6f95128398ea73f65631fde367bc6ecc7f17)

## 真机验证

60 Hz 对照使用同一 K226 安装包，两组均读回 `chip-id = 0x8103`，只切换 WindowServer 偏好。暂停 QQ 音乐唱片页并重放同一拖窗轨迹，预拖 7 秒后计时 22 秒。

| 指标 | 原设置 | 修复后 |
| --- | ---: | ---: |
| 实显 FPS | 33.05 | **60.00** |
| 帧间隔 P95 | 50.00 ms | 16.68 ms |
| 独立全屏清除次数 | 732 | **0** |

K229 保留上述修复并以 `--refresh 120` 启动客体，确认内屏实际运行在 120 Hz。相同的暂停唱片拖窗场景中，66 秒实显 **7,705 帧**，平均 **116.74 FPS**，最快连续一秒 **120.00 FPS**，帧间隔 P95 为 **8.49 ms**。测试保留透明、阴影和模糊，采样窗口内没有 GPU 设备丢失。

实显帧按 SurfaceFlinger 上屏的新缓冲区计数。结果来自 M367FC 的内屏和本地测试构建，外屏与长期负载需单独验证。[上游讨论 #4723](https://github.com/tiann/iDroid/discussions/4723)

## 旧包和当前代码

[早期 4K／60 Hz 基线](xring-o3-4k60-baseline.md)以归档 APK 为准。归档内核与 pace1 产物的哈希一致，保留的内核源码对应 `1b5a7c5f` 加 `308098a6` 的交换节奏改动。该记录与本页的内屏原生 HiDPI 测试采用不同渲染尺寸。

[完整实验记录与复核步骤](https://github.com/TeslaZY/iDroid/blob/b42cdd24d52744f4c301fa65b3376212b43ba637/docs/gpu/xring-o3-60fps-regression.md)
