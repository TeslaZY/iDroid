<!-- SPDX-License-Identifier: GPL-3.0-or-later -->
# 玄戒 O3 的 4K 60 Hz 日用基线

本地标签 `xring-o3-4k60-tapdaily` 记录 M367FC 上的 GPU 优化和测量方法。2026-12-24，内屏、原厂 Mali、3840×2160@224 绘制，macOS 逻辑桌面为 1920×1080 HiDPI，刷新参数为 `--refresh 60`。保留透明、阴影、模糊、现有纹理池和防黑闪回填。刷新率来自运行参数，切换 Git 标签不会自动改变设备设置。

**复测时以归档 APK 为准。** 实测包的内核与标签源码存在差异。归档内核与 pace1 产物哈希一致，其构建目录的内核源码对应 `1b5a7c5f` 加 `308098a6` 的交换节奏改动。详见[拖窗帧率回退复核](xring-o3-60fps-regression.md#旧包和当前代码)。

## 有效改动

| 主仓库提交 | 保留的内容 |
|---|---|
| `308098a6` | 调整 macOS 交换节奏和待显示画面的合并顺序，减少拖动时排队 |
| `45df41ec` | 在适用的 Mali 路径上使用绘制生成完整 BGRA 快照 |
| `ced644a9` | 允许符合条件的 4K 快照使用默认压缩布局，保留客体表面的保护 |
| `09dc27e6` | 保留局部 BGRA 加载，限定可使用默认布局的 4K 缓存图像 |
| `a994fcb2` | 为有独立采样索引的 2624×1792 私有 BGRA 中间图降低跨行读取成本 |

上述提交都是本标签的祖先。最后一项之后到本标签的差异只有离线工具、测试和文档。没有合入跳过 4K 回填、放宽全部纹理压缩、复制分块、串行预读或批量预映射实验。诊断代码不进入日用路径。

## 核验

- `reims-vgpu` 工作副本为 `33e7954fcadcd9727e6a10dded5a8a63cda7dfc6`，61 个补丁重放后的树为 `bdba54a7e672edd8bdc2542c7b905df1b874d3be`。
- `metal2vulkan` 工作副本为 `f0dae1a420d64fd01611020a69a07c5bea2ac90b`，117 个补丁重放后的树为 `ca2e5ff585b599c6a13b8c600a333081e81d871c`。
- 从两个仓库各自的 `refs/idroid/base` 在独立 Git 索引按 series 重放，结果均与对应 HEAD 的文件树一致。不同环境应用补丁后提交 ID 可能变化，以树为准。临时源码目录中的九处文件差异经相同 rustfmt 规范化后完全一致。
- 按 APK 构建脚本对已保留的原始 GPU 构建产物执行 NDK 去调试信息步骤，两个二进制与下表中 APK 的对应内容逐字节一致。未进行整个 APK 的全新可重复构建。
- 主机运行库 387 项通过、2 项忽略。性能分析工具 109 项通过。

| 本地文件或 APK 内容 | SHA-256 |
|---|---|
| TapDaily.apk | `8271bedfc637357e250bd85d0eb4a091321b6e0eb9c1de5cdf48b829ee0f4ca2` |
| libreims_vgpu.so | `3d7eb77f8da3224d11848cd7eae258e31804f6ee76f5530d7778d35478db0927` |
| libgpuhost.so | `ea0f84851f3e36499187c80c4e8f8618903a6afeaf374e625d3af273fe50f642` |
| libikernel.so | `3cbda3962fcaedf6b892a268fff810b588909332e5ba9a9485854e4caefc7493` |
| ikernel.args | `ed2adb8f8a6d0a172d80da00e7a6ea6a65ddc040363b515c20229537164afe09` |
| gpu-host.args | `18a86413cae55c66b09301eece8a4b1387819ba099c7f46610f907cf03002bb3` |

在本机单独保留安装包、两份参数和校验清单，均不提交 Git。没有复制 macOS 数据。核对源码和本机存档可使用以下命令。

```sh
git show --no-patch xring-o3-4k60-tapdaily
scripts/gpu-sources.sh reims-vgpu metal2vulkan
(cd work/src/metal2vulkan && cargo test --offline --locked -j4 -p metal2vulkan-runtime --lib)
python3 -m unittest discover -s gpu/perf -p 'test_*.py'
(cd work/repair/o3-writer/baseline-4k60 && shasum -a 256 -c SHA256SUMS)
```

## 验收边界

TapLong 在 130 秒连续拖窗中实显 7,766 帧，平均 59.738 FPS，有 34 个超过 25 ms 的间隔。静止播放 30 秒实显 1,799 帧，平均 59.967 FPS，有 1 个长间隔。另一次 OffVerify 使用暂停页面和不同轨迹，132 秒实显 7,918 帧，平均 59.985 FPS，有 2 个长间隔。不同场景分开比较。日用版仍有低频黑闪反馈，历史候选的固定屏幕边线已在录屏复现。此标签用于回退和对照，不保证每帧满足 16.67 ms。

详见[排队节奏](xring-o3-qq-music-hidpi.md)、[逐阶段测量和黑闪复核](xring-o3-stage-preload.md)、[逐帧记录](xring-o3-frame-ledger.md)、[工作期](xring-o3-gpu-work-periods.md)和[纹理版本实验](xring-o3-snapshot-versions.md)。
