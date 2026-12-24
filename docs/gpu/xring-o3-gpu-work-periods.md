<!-- SPDX-License-Identifier: GPL-3.0-or-later -->
# 玄戒 O3 拖窗期间，GPU 在等软件吗？

2026-12-24，M367FC，HyperOS 4，原厂 Mali，内屏 60 Hz，macOS 1920×1080 HiDPI。沿用[写入队列实验](xring-o3-writer-queue.md)的 183 原日用包，不改内存池、画质、特效和回执策略。本轮未更换 APK，未开启逐帧调试。

**结论**　四段拖窗中有 694 个呈现间隔超过 1.5 次刷新周期。按 Android 对 iDroid UID 的活动计时，685 个间隔里的活动时间下限达到 95%。长时间没有 GPU 工作不能解释大部分卡顿。优先排查每次窗口合成发给 GPU 的工作量、访问带宽和同步代价。当前证据没有给出 Mali 计算单元利用率、带宽饱和度或物理性能上限。

## 原日用包实测

QQ 音乐《座位》，沿用标题栏水平正弦拖窗，每秒一周、振幅 90、每秒 60 个位置。以同一时钟记录开始时间。屏幕 FPS 是指定区间内 iDroid 图层的不同缓冲呈现次数除以秒数。静止页面帧率低反映更新少，不用来评价流畅度。表中长间隔只对拖窗计数。

| 轨迹及阶段 | 状态 | 秒 | 屏幕 FPS | GPU 活动时间 | 长间隔中活动下限 ≥95% |
| --- | --- | ---: | ---: | ---: | ---: |
| stock / Away | 唱片页暂停，指针移出 | 8 | 50.88 | 99.78% | — |
| stock / Play | 唱片页播放 | 10 | 49.40 | 100.00% | — |
| stock / Drag | 播放中拖窗 | 13 | 44.46 | 99.76% | 197 / 197 |
| base / Main | 收起唱片页，主页暂停 | 9 | 1.67 | 5.79% | — |
| base / Mini | 最小化 | 10 | 1.40 | 1.14% | — |
| base / Plain | 暂停时拖动主页 | 13 | 44.31 | 99.55% | 200 / 201 |
| repeat / PlainAgain | 暂停时拖动主页 | 13 | 43.69 | 98.98% | 197 / 205 |
| repeat / DiscStill | 再开唱片页，暂停且指针移出 | 8 | 60.00 | 98.57% | — |
| repeat / DiscDrag | 暂停时拖动唱片页 | 13 | 53.00 | 99.71% | 91 / 91 |
| repeat / Static | 再收起唱片页，主页暂停 | 8 | 1.62 | 5.94% | — |

两次拖动暂停的普通主页也能重现，故不依赖唱片动画。唱片页即使暂停仍有持续的缓冲提交，指针移开后也存在。收起页面是临时降低静置负载的办法。尚未单独确认是应用定时重绘、合成器反复更新还是两者叠加。

三次采样的负载与时钟并不恒定。例如 stock 拖动期间 gpu_frequency 的 ID 1 报告值为 748800000，base 拖动时主要为 124800000。该计数器 ID 与工作期 ID 不同，不能直接对应具体核心或据此断言降频。两种场景都出现约 44 FPS，尚不能把差异归因于频率。以上是现场观测，不能将不同轨迹的 FPS 差全算作单一变量的收益。

## 分层证据

1. **应用与窗口合成**　同尺寸普通窗口静止时负载低，移动即持续有工作。合成器对窗口位置变化的处理值得优先分析。当前样本包含 Activity Monitor 的 GPU 历史浮窗，未隔离其遮挡影响。
2. **显示请求与写入队列**　[前次按序号追踪](xring-o3-writer-queue.md)中，写入提交回调到 show_ready 放行 P95 为 0.04 ms。等待通常发生在此前的写入者提交，软件在途上限能解释阻塞点。仅改排队策略未使帧率和延迟同时改善。
3. **解码、提交和 GPU 执行**　单独复算[此前 F60](xring-o3-frame-ledger.md)四轮拖窗的 1:4 抽样，未将不同启动的记录逐帧拼接。1,451 个包含 4K 目标的完整样本中，开始记录到提交、提交到调度、调度到 GPU 开始、GPU 区间的中位数依次为 3.66、0.039、35.63、8.98 ms。调度到开始包含排队及依赖，记录到提交也不等于纯 CPU 执行。不同命令可重叠，不能相加为单帧时间。
4. **4K 渲染**　上述命令缓冲里共记录 30,091 个 R/C 区间。7,602 个 3840×2160 渲染区间都标记 Load+Store，合计 9,280.07 / 13,345.01 ms，占 69.54%。每个样本中位 5 个 4K 区间，P95 为 8 个。播放对照占 69.08%。统计限于含 4K 目标的样本，不能解释为整个 GPU 的复制时间比例。metal2vulkan-runtime/src/render_encoder.rs 在 trace.render 之后才经 rendering 调用 stage_preload，直到 pass.end 后才 trace.end。计时含前序停顿、符合条件时的快照与回填、实际绘制和结束操作。Load+Store 标签也不能证明每次都完整读写了显存。
5. **最终显示**　F60 的 692 个 2560×1706 窗口缓冲样本，GPU 区间中位 0.617 ms，P95 为 0.784 ms。末端绘制相对较短，本轮 Android 的工作期与慢帧高度重合。两者都不能排除部分卡顿还来自缓冲排队和刷新时机。

## 计量方法和复查

- 普通 ADB 运行 Perfetto，linux.ftrace 只采 power/gpu_work_period 和 power/gpu_frequency。按实际 iDroid UID 和 GPU 0 过滤，使用工作期载荷 start_time_ns、end_time_ns 和 total_active_duration_ns。使用 MONOTONIC 对齐拖动起点和 SurfaceFlinger 的呈现时间，不能拿 ftrace 事件送达时间直接对齐。三份轨迹都未发现丢事件标记、同 UID 重叠工作期或非法时长。
- 工作期长度 L、活动时长 A 与待测区间重合 X 时，活动时间下限为 max(0, A − (L − X))，上限为 min(A, X)。分段相加，不按比例猜测活动在工作期内的分布。该指标涵盖 iDroid 整个 UID，包括其他客体应用和驱动记账的工作。macOS GPU History 另由虚拟 GPU 已完成命令的时间区间估算。
- 用 [work_periods.py](../../gpu/perf/work_periods.py) 同时分析未压缩 Perfetto 轨迹与 [present.py](../../gpu/perf/present.py) 校验过的面板快照。读取轨迹需 Python perfetto 包。此次本机已有环境，原始记录未上传。以播放时拖窗为例，在项目根目录运行下列命令。更换设备或重新安装后须重新核对 UID。

```sh
dir=work/repair/o3-writer/layers
start=$(cat "$dir/Drag-start")
work/repair/o3-version/ptr/bin/python gpu/perf/work_periods.py \
  "$dir/stock.pf" "$dir/stockglass.txt" --uid 10274 --gpu 0 \
  --start-ns "$start" --end-ns "$((start + 13000000000))"
python3 -m unittest discover -s gpu/perf -p 'test_*.py'
```

下一步应在同一条提交内分别给快照生成、回填和后续绘制计时，按实际受影响的区域及字节数分组，同时保留未采样对照。要先量化计时本身的干扰，避免为时间戳强行拆分渲染通道。此前[纹理版本追踪](xring-o3-snapshot-versions.md)没有证明整张复用安全，不能直接省略未验证的拷贝。
