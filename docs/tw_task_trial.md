# 序章首条任务的安卓实测复核

台服 `63.1.1.79`，离线安卓模拟器上的真实客户端。任务 15229 仍为 `server-only draft`。**两个角色重登后都能看到任务，点击后都向目标移动，抵达时仍显示“尸体堆 0/1”。** 调试命令已经把两人设为进行中。未观察到自然接取、推进、交付或领奖。没有操作实体手机。

## 画面和角色版本

人工比对了 26 张[原始截图](../runtime/HJYY-Dev/checks/tw-live/shots/)的任务栏、人物动作和加载状态。编号对应文件名前缀。表中的版本是角色数据修订号。A、B 是本轮报告代号，重启前后的临时实体号可能互换。

| 截图 | 操作及实际所见 |
|---|---|
| 90、91 双端，92 | 两人起初都无任务。控制台给 B 发放可接实例，B 从 31 到 32，状态为 INIT 2。双方任务栏仍无标题。 |
| 101、105、106、114 | 101 的聊天框挡住了任务栏。B 重登后仍为 32，105 和 106 可见任务栏空白。 |
| 116、117、118 | 控制台将 B 设为 DOING 3，版本升至 33，再指定追踪升至 34。116 无标题，117 包含省电、唤醒和点任务页签的画面，均未显示目标。重登后 [118](../runtime/HJYY-Dev/checks/tw-live/shots/118-after-track.png) 显示序章和 0/1。 |
| 119、120 | B 点击后移动，停下时[目标仍为 0/1](../runtime/HJYY-Dev/checks/tw-live/shots/120-at-trap.png)。旧服将调用记在未处理日志，确认新值匹配本人进行中的实例，不能认作已成功处理。 |
| 121、122 | A 从 55 经手工发放升到 56，再手工接取升到 57。**没有预设追踪**。121 无标题，122 的进度条画面仍在加载。[加载完成](../runtime/HJYY-Dev/checks/tw-live/shots/122-doing-loaded.png)后已显示序章和 0/1。 |
| 123、124 | A 点击时[显示自动寻路](../runtime/HJYY-Dev/checks/tw-live/shots/123-track-tap.png)。服务端记录追踪变更，版本升到 58。[停下后](../runtime/HJYY-Dev/checks/tw-live/shots/124-task-arrived.png)仍为 0/1。 |
| 125、126 | A 再点时任务栏高亮，仍为 0/1。两个点击窗口都记录了 `invalid_id`。125 没有旧值类型记录，126 只能确认 `other_bytes`。 |
| 127、128、129 | 重启后 A 仍为 58，B 仍为 34。两人再点均记录 `single_byte` 和 `unchanged`，没有新增任务属性变更。[128](../runtime/HJYY-Dev/checks/tw-live/shots/128-track-saved.png) 显示自动寻路，[129](../runtime/HJYY-Dev/checks/tw-live/shots/129-track-b.png) 仍显示 0/1。A 此后升到 59 对应世界聊天扣款。 |

北京时间 20:20:54 和 20:21:07 还有两次点击，均在 126 的截止标记之后。两次都记录了旧值为单字节、新值为当前任务。后一次有拒绝日志，前一次没有单独的拒绝行。拒绝计数从 2 跳至 4，无法把每个计数精确归入某条未记录的调用。不能倒推 125 和 126 的字节长度。

## 移动与目标

[任务查询依据](tw_opening.md)给出 `tasks[15229].trap_space_no=74`、`target_trap=7`。用 `spaces.s74.trap[7].position` 作参照，水平距离取 X、Z 平面距离，高度差是角色 Y 减去目标 Y。点击窗口的开始和结束只用于匹配上行。移动可以持续到截图之后，核验取同一会话、同一场景从调用开始至下一次任务点击或人工传送前的最后一条 `checked_position`，再与报告时间线逐条核对。

| 点击 | 角色 | 水平距离 | 高度差 |
|---|---|---:|---:|
| 119 | B | 0.5966 | +0.0229 |
| 123 | A | 0.2947 | +0.0186 |
| 128 | A | 0.2937 | +0.0186 |
| 129 | B | 0.5961 | +0.0229 |

触发点的 `radius` 和 `height` 都是 1。任务行的 `trap_type=2`、`trap_state=1`、`trap_necessary=1` 与场景行的 `type=0` 属于不同表。距离只能说明角色已经靠近。触发形状、判定方、交互次序和完成条件都未确认。

单独核对了[交互点表](../runtime/HJYY-Dev/checks/tw-live/lookup-interaction/tables/spaces.s74.interactPointStuff.json)的全部 13 行。该表来自 `HD/bin_table/index220#144`，保留原表名的大小写。它只列 `serial_id`、`No`、`state`、`position`、`orientation`、`is_loaded`。距上述触发点最近的是序号 1、`No=21961`，水平距离 1.2027，高度差 +0.1255。同序号 7 的 `No=21962`，水平距离 323.1298。13 行都没有直接给出任务号或触发点外键，不能由邻近或同号确定关联。

## 事件编号的证据边界

- 在 17,346 行 `tasks` 中，1,729 行有 `need_event_no`。其中 1,724 行与本行 `event_npc_no` 一致，5 行不同。序章两组门派任务分别写了 515099、515100，15240 写了 515101。15229 和 15251 都没有 `need_event_no`。同场景的 `spaces.s74.event[7].No=33` 对应带效果字段的一行，没有证据将它与任务 15229 串联。
- [任务契约](../../hjyy-server-research/M2_GAMEPLAY_DATA_SPEC.md#L289-L313)和[调用目录](../../hjyy-server-research/exported_tw_data/rpc_catalog_full.json)显示，`rpc_change_current_task` 是切换追踪的上行。下行 `task_event_from_server` 有整数 `event` 和列表 `keys`，另有 `finish_task_event_back`。资料没有给出该目标使用的事件枚举、进度属性路径或更新顺序。
- `animation_no` 指向 15226。目录有下行 `task_play_fetch_animation`、`task_play_finish_animation` 和上行 `finish_task_animation`，尚未确认该任务对应哪一条。触发点序号、任务属性、动画号、场景事件号和调用索引均不能直接填入下行的 `event`。

## 复跑范围

在服务端根目录执行 `python3 -B scripts/verify_tw_task_trial.py`。默认只向终端输出脱敏 JSON。指定 `--out` 只新建文件，拒绝覆盖。[本次结果](../runtime/HJYY-Dev/checks/tw-live/task-trial.json)可与复跑输出比较。

核验使用[本轮报告和点击时间标记](../runtime/HJYY-Dev/checks/tw-live/)及[已关闭会话日志](../runtime/HJYY-Dev/catalog-server/logs/)。仅取 2026 年 12 月 22 日 19:56 至 20:25 的六轮已停止服务、九份有完整登录退出记录的报告。控制台流水没有独立时间戳，按行序、当轮实体、操作和修订号对照。六次 `tasks_data` 更新都只发给当时的本人，同场观察者创建记录中也没有任务字段。重启前后读回一致是持久化的外部证据，脚本不打开存档，无法判断底层写盘时机。

脚本对人工看过的截图按固定顺序核对 SHA-256 摘要，不自动识别文字。若截图改变，需要重新看图。按 `.start` 和 `.stop` 关联点击窗口，交叉检查协议日志、未处理调用、拒绝记录、角色变更和报告中的位置。仅在这批日志中未见接取或完成请求，不能证明客户端永远不发送，也不能据此直接设为完成。
