# A2.04　进场与切图时的脚本异常

依据[台服 63.1.1.79 逐处反汇编](../../hjyy-server-research/A2_SCRIPT_ERRORS_AND_ATTR_SPEC.md)，历史轨迹的九个位置已分类。上报数和异常位置没有共同编号，不据此声称上报全部消失。

- 两个动画组件的 770、1147 行，以及任务管理器 1383、主角服务 467、本地 NPC 管理器 314、任务服务 1828、交互助手 81 行，都有紧邻的异常捕获。客户端用这些分支处理对象未建好、参数为空或收到单个整数的情况。保留客户端逻辑。
- 周年活动的第 31 行在 2022 年活动结束后取不到当前阶段。此异常未捕获，不伪造活动时间或投票数据。
- 经脉服务第 110 行读取缺失方案的 `points`。从 `698f776` 开始为查看者初始化经脉，本次按两张表核对十份空方案并补齐 `No`。旧档无需预先拥有经脉记录。安卓实测结果单独记录。

## 进场时发生了什么

7 份 `entry-probe/*errors.txt` 中，6 份有 12 条上报，[另 1 份](../runtime/HJYY-Dev/checks/entry-probe/read-errors.txt)有 13 条。相邻记录间隔不超过 50 毫秒就分在一组，前 12 条均分成 **1、3、2、1、1、3、1**。同一毫秒内的记录均保留。这个分组只描述时间间隔。

对照[上报时刻](../runtime/HJYY-Dev/checks/entry-probe/world-errors.txt)与[进场流程](../runtime/HJYY-Dev/checks/entry-probe/world.trace)，该轮首条上报比 `on_become_player` 早约 26 秒。完整轨迹记录了 20 次异常，其中可能包含脚本自行处理的异常。

## 九处重复出现的异常

[类型记录](../runtime/HJYY-Dev/checks/entry-probe/types.trace)和[读取记录](../runtime/HJYY-Dev/checks/entry-probe/read.trace)都出现了以下 5 处属性错误和 4 处类型错误。表中行号来自历史轨迹。

| 函数 | 行号 | 当时的操作 |
|---|---:|---|
| `apply_synced_graph_params`（`entity`） | 770 | 从空对象读取 `base` |
| `task_manager.create_my_branch_tasks` | 1383 | 对空对象取下标 |
| `main_player.notify_move_mode_change` | 467 | 从空对象读取 `statem` |
| `jingmai_service.get_xuewei_level` | 110 | 把字典的 `points` 当作对象属性读取 |
| `local_npc_aoi_manager.get_npc_pos` | 314 | 对整数取下标 |
| `task_service.check_task_finished` | 1828 | 将整数当作可迭代对象 |
| `all_server2022_infer_handler.vote_id` | 31 | 从空对象读取 `get` |
| `apply_synced_graph_params`（`entity_new`） | 1147 | 从空对象读取 `base` |
| `npc_interaction_helper.reg_one_npc` | 81 | 对不支持长度查询的对象调用 `len` |

[服务端进场数据](../src/hjyy/sync/snapshot.py)给本人发送两个空字典。[客户端记录](../runtime/HJYY-Dev/checks/entry-probe/shape.trace)显示 `tasks_data` 为 `Tasks`，条目类型为 `Task`，`tasks_finish_map` 为 `FinishTasks`。任务服务第 1828 行尝试迭代单个整数并捕获类型错误，不能据此判定任务容器类型错误。

## 切图每次多一条的证据

[四次切图](../runtime/HJYY-Dev/checks/m1d-visit/report-a-retry.json)期间，上报数从 [12](../runtime/HJYY-Dev/checks/m1d-visit/a-retry-ready-health.log) 增到 [14](../runtime/HJYY-Dev/checks/m1d-visit/a-retry-recovered-health.log)，最后为 [16](../runtime/HJYY-Dev/checks/m1d-visit/a-retry-after-health.log)。[留守角色](../runtime/HJYY-Dev/checks/m1d-visit/b-retry-after-health.log)仍为 12。四次切图只有三次到达确认。健康日志只保留计数和最后上报时刻，缺少调用栈。滚动日志还会丢弃旧记录，不能把不同快照的数字相加。

核对[移动](../runtime/HJYY-Dev/checks/m1d-position/report-a-first.json)、[动作](../runtime/HJYY-Dev/checks/m1d-action/report-a-signal.json)、[切图](../runtime/HJYY-Dev/checks/m1d-visit/report-a-timeout.json)和[连续游玩](../runtime/HJYY-Dev/checks/m1g-tour/report-b-main.json)四组共 23 份会话报告后发现，每多切一次图，以下五种未处理调用的次数下限（`calls_at_least`）都增加 1。

- `rpc_formation_get_all_benefit_event`、`rpc_guild_home_world_stop_offline_work`、`rpc_interactcom_stand_up`、`weather_get_all_spaces_data` 的记录数均为切图次数加 1。
- `hongbao_refresh_ts` 的记录数为切图次数加 2。

这些调用随场景加载一起出现，尚无证据表明其中哪一种触发了上报。

**下一步**可在同一轮离线验证中安排一名角色留守，另一名往返两图，另做一次加载超时对照。按同一时间轴比对切图、加载完成、到达确认、上报和脱敏异常位置。先找出每次切图都会出现、留守时没有的异常，再单独验证对应字段或回调。

[汇总工具](../scripts/script_report.py)逐文件输出结果。以下命令在项目根目录运行，可复核[已保存的四份摘要](../runtime/HJYY-Dev/checks/m1g-tour/entry-report.json)。

```bash
python3 -B scripts/script_report.py runtime/HJYY-Dev/checks/entry-probe/{shape.trace,shape-errors.txt,world.trace,read.trace}
```
