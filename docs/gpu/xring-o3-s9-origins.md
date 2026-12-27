<!-- SPDX-License-Identifier: GPL-3.0-or-later -->
# S9 的供帧空档和前序合成积压

本次仅重算本机已有记录。未操作平板，未修改运行路径。S9 的计时环只够检查换页和显示线程边界。S8clock 的本地重放和 S7trace 的详细 GPU 日志各自独立，只能检验机制，不能给 S9 的某一帧补时间戳。

## P0 下一笔命令在哪里变晚

### S9 在空档前已经取走了什么

取 B1、B2 首次触发新限流之前的共同 3458.158 ms。以 120 Hz 的名义周期 T 作为筛选尺度。相邻两次事件 7（Q）相距超过 1.5T，且其中最长一段应用 GPU 工作记账空档至少为 T/2。只计两端都有工作记录的空档，裁到 Q 区间。不把 UID 空档等同于整颗 GPU 空闲。每行分母为相邻 Q 的区间数。

| 场次 | 计划折返前后各 100 ms | 其他区间 | 前一笔事件 14 已在空档前返回 | 前一笔事件 8 已在空档前取走 | 最晚取走相对空档起点 |
| --- | ---: | ---: | ---: | ---: | ---: |
| B1 | 7/59 | 22/281 | 28/29 | 28/29 | +49.536 µs |
| B2 | 13/53 | 38/258 | 50/51 | 50/51 | +32.672 µs |

窗口按区间起点归类，100 ms 是分析用的分层范围。根据 [panel-drag.c](../../gpu/perf/panel-drag.c) 的余弦轨迹，跨区在整数秒折返，水平正弦轨迹在半整数秒折返。发送位置只代表工具的输入。表中 60/80 段发生在折返区外。B2 额外的 22 段里有 16 段在折返区外。不能用折返减速概括差异。

事件 7 在准入前，14 是入队操作返回，8 是显示线程弹出队首。前一笔请求直接卡在这两步的时间不足以覆盖数毫秒空档。弹出后仍可能等写入者、呈现回执或资源回收。此处不排除更早的反压。另见 [首次限流分析](xring-o3-s9-onset.md)。

### S8clock 把下一位写入者换成同队第一笔命令再核对

按事件 17 的 swap 和主机呈现号，接 PGATE push 的单写入者队列及序号 p。要求 p 到下一显示写入者 q 的所有 taken 标记齐全。取 p+1 的 PGATE taken 作为“进入处理”，即使它不写显示页也计入。检查相邻 Q 之间有无中间命令。以间隔 0.75T 至 1.25T 作描述性对照。按间隔筛过的中位数不能用于估算优化收益。

| 重放及分组 | 匹配/符合 | q=p+1 | 前一 Q 到进入处理，中位 ms | 进入处理到下一 swap_end 入口，中位 ms |
| --- | ---: | ---: | ---: | ---: |
| 跨区，慢且有空档 | 20/20 | 19 | 21.430 | 0.393 |
| 跨区，对照 | 172/185 | 171 | 8.241 | 0.213 |
| 水平，慢且有空档 | 75/75 | 69 | 22.762 | 0.304 |
| 水平，对照 | 241/241 | 241 | 8.469 | 0.207 |

- 95 段的 p+1 均在空档开始后进入处理。88 段直接到下一写入者，7 段 q=p+3。前一主机 FrameTrace End 都早于 p+1。仅 20 段前一 swap 的事件 9 更早。9 标在 frame_info_tell 的条件检查前，不能拿它当客体已收消息。另 75 段足以排除逐帧等上一帧该反馈才能推进的解释。
- 94 段能找到隔一帧相同的显示页编号，94 段的那次输出复制都在空档前结束，93 段的写入者 finished 标记也早于空档。相同表面编号不能证明资源代次或所有引用已经释放。不能据此删同步。
- 94 段在进入处理前有至少两个不同的 HID 队列尾值，87 段有可见光标更新。95 段的 swap 编号跳过数都等于两次 Q 间的可见光标更新次数。[iokit.cpp](../../kernel/iokit.cpp) 的 cursor_only 分支可只更新光标。计数吻合，不足以证明某个具体编号的掩码，更不能把光标移动视为桌面已绘制。
- S8clock 的 68/95 段落在折返区。去掉这些后，跨区 5 段、水平 22 段均为 q=p+1，均有光标更新，均早于前一帧的事件 9 进入处理。Q 到进入处理的中位数仍为 21.211 和 17.837 ms。S8clock 的位置分布与 S9 不同。

例子为水平重放 swap 10522 到 10527。前一 Q 取零，主机 End 在 +5.980 ms，空档起于 +18.654 ms，上一写入者 finished 在 +19.123 ms，同队 6737 到 +28.329 ms 才进入处理。下一 swap_end 为 +28.638 ms，Q 为 +28.639 ms，10522 的事件 9 在 +31.469 ms。空档到进入处理相隔 9.675 ms。不能把这段直接算成 WindowServer 睡眠或驱动调用。

### 源码中最容易误判的时间点

**PGATE taken 位于主机取环之后，还隔着控制消息依赖。** 旧探针在 S8clock 的 graphics.rs 第 5474 行记录它。下面路径均相对 work/src/reims-vgpu，诊断副本位于 work/next/s8-gap/diag/reims-vgpu。行号可能随探针移动。

1. guest/bundle/src/RgfxCommandObjects.mm 的命令创建、commit、rgfxPostReady、rgfxPost 分别涉及编码、提交前工作、队首就绪和等待呈现计数、控制消息。新命令就绪仍可能排在旧的未就绪命令之后。仅凭代码不能断定本轮命中了呈现等待。
2. RgfxRingWriter.cpp 的 tryPost 在写 producer 之前写 posted 时间。批量路径会再执行 flushPublishing，由 [gpu-host.cpp](../../gpu/host/gpu-host.cpp) 的 SubmitBatch 处理控制消息后调用 rgfxQueuePublish。直发路径自己写 producer，再按消费者状态决定是否通知。posted 到实际可见之间也可能有工作。
3. crates/reims-vgpu-graphics/src/device.rs 的 take_queue_messages 在 consumer.next 后取 taken_ns。然后检查控制环 backlog 的 waits_for、own，比较 control_done 与 lanes.through，必要时进入 gate.wait_offering。还可能由当前线程帮助消费控制消息。先在门铃线程早答的路径也要区别处理。
4. 通过上述步骤才到 note_guest_times、host.command_buffer、crates/reims-vgpu/src/graphics.rs 的 handle_stage3 和 PGATE taken。早答 CB_SUBMITTED、此处的 PGATE taken、Vulkan 返回后的 PGATE submitted 是三个不同事件。

**为什么现有包无法继续细分。** S9 冻结版 gpu/host/gpu-host.cpp 的 kCarriedHi 只取 PIPELINE_KEYS、PIPELINE_ANSWERS，未协商第 44 位 RGFX_FEATURE_GUEST_TIMES。kernel/gpu.cpp 的 kRgfxSelFeatures 对高位返回 taken。RgfxMetalDevice+CommandBuffer.mm 因此不会开启 stampsGuestTimes。只提高 cb_times 的日志级别取不到缺失的时间。

后续诊断可沿用 device/guest_times.rs 的 cbguest 事件，以队列和 seq 为键。先校验协商结果、命令中实际存在的时间和时钟误差。参考 kext 写 ring 0 的时钟偏移与误差上界，iDroid 走自己的桥接，不能默认已经写入。误差上界为零时只取 encode、post_wait、held，queued 和 transport 必须留空。没有客体唤醒时间时，began 之前也只能叫创建前间隔。最少再记录同一笔的合成唤醒、began、commit、posted、实际 producer 发布、ring_free、taken_ns、等待前后的控制序号和进入 handle_stage3 的时刻。先辨别是否有控制依赖，再区分控制环排队和同上下文任务尚未完成。

## P1 显示线程等待时提交线程是否还在推进

对 S7trace 独立复算 [慢回执](xring-o3-s9-critical.md)。取主机 Posted 至 Notified 和写入者末段 scheduled 至 submitted 的交集。只保留可按 GPU 起点及各段耗时匹配，且同队较早序号连续追到区间起点的样本。更早的 PGATE submitted 严格位于交集内部才计入。

| 类型 | 可核对/慢回执 | 期间有更早 submitted | 等待合计 ms | 起点至最后一笔更早回调合计 ms | 更早 GPU 区间并集合计 ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| drawn | 278/335 | 185 | 7700.221 | 4052.274 | 7309.443 |
| pending | 40/58 | 40 | 2001.006 | 1355.626 | 1965.412 |

metal2vulkan-runtime 的 submit.rs 中，room 在少于两组时放行，否则要求少于三组且排除队首后的预计总耗时不超过 16 ms。waits_for_room 还看信号和当前批次，Fifo::goes 有 stop 和 send_through 例外。scheduled 可以早于真正放行。submit 在获取 core.queue 和调用 queue_submit2 后，通过 command.rs 的 run_submit_handlers 同步执行回调。

40 次可核对超时都有同队提交进展，因此不能归因于同一次连续队列锁等待或一次驱动调用占满整个区间。到最后一笔回调为止可能包含多次短等待、同批回调和执行工作。剩余 645.380 ms 也不能当成驱动耗时。要分开这三种等待，需要按提交组关联 in_flight、预计 run、放行原因、锁请求和获得、每次驱动调用的进出。旧日志没有这些记录。

## P2 前序合成有多少工作落在等待区间

仅统计上述连续历史的早期命令。S7trace 的 render_encoder.rs 以 extent 为标签，Snapshot3408x2272 和 SeedAndDraw3408x2272 在 pass_trace.rs 记录配对的 BOTTOM_OF_PIPE 时间戳。后者包含回填及后续绘制。标签不能证明所有像素都写入。@ 后是中断计数，没有段内绝对位置。

若某段长 D，与等待交集为 L，目标工序总时长为 C，交集内目标时长介于 max(0,C−D+L) 与 min(C,L)。对合计先合并两类工序再算边界，校准后区间重叠从下界扣除并以并集限制上界。

| 类型 | 快照 ms | 回填及绘制 ms | 两者合计 ms | 占对应等待区间 |
| --- | ---: | ---: | ---: | ---: |
| drawn | 1658–2103 | 2310–2820 | 4214–4715 | 54.7%–61.2% |
| pending | 399–553 | 571–778 | 1068–1282 | 53.4%–64.1% |

这是时间重叠范围，无法据此计算可以省下的时间。P1 和 P2 使用同一时间窗，不能相加。没有新证据证明旧内容不再被 Load、透明合成、跨提交读取使用。保留原有快照、屏障和写回。

## 复核

运行环境需要 Perfetto Python protobuf。离线脚本只读取本地归档。换成其他轨迹、分辨率或队列前需重新核对参数。

```sh
python3 -B gpu/perf/swap_origins.py work/next
python3 -B -m unittest discover -s gpu/perf -p 'test_swap*.py'
```
