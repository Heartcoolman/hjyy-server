# A2.04 进场与切图的九处脚本异常

按台服 63.1.1.79 的[逐处字节码核对](../../hjyy-server-research/A2_SCRIPT_ERRORS_AND_ATTR_SPEC.md)，[类型轨迹](../runtime/HJYY-Dev/checks/entry-probe/types.trace)和[读取轨迹](../runtime/HJYY-Dev/checks/entry-probe/read.trace)中有七处异常由客户端自行捕获，一处涉及过期活动，一处由服务端补全经脉方案。下表行号来自旧轨迹。

| 调用位置 | 触发条件 | 处理 |
|---|---|---|
| entity.apply_synced_graph_params 770 | 空对象没有 base | 客户端捕获 |
| entity_new.apply_synced_graph_params 1147 | 空对象没有 base | 客户端捕获 |
| task_manager.create_my_branch_tasks 1383 | 对空对象取下标 | 客户端捕获 |
| main_player.notify_move_mode_change 467 | 空对象没有 statem | 客户端捕获 |
| local_npc_aoi_manager.get_npc_pos 314 | 对整数取下标 | 客户端捕获 |
| task_service.check_task_finished 1828 | 迭代单个整数 | 客户端捕获 |
| npc_interaction_helper.reg_one_npc 81 | 参数不支持 len | 客户端捕获 |
| all_server2022_infer_handler.vote_id 31 | 2022 年周年活动阶段已不存在 | 未捕获，保留真实日期 |
| jingmai_service.get_xuewei_level 110 | 方案缺失后，从普通字典取 points 属性 | 已补齐十份方案 |

[客户端类型](../runtime/HJYY-Dev/checks/entry-probe/shape.trace)确认任务集合为 Tasks，条目为 Task，已完成集合为 FinishTasks。保留这些类型。经脉方案按两张实表绑定 1 至 10，含 ID、No、points、lines，旧档无需先有经脉数据。[下发前检查](../src/hjyy/diagnostics/replay.py)逐键比较本人和旁观者的真实消息。

## 2026 年 12 月 23 日双安卓对照

- [三次连接](../runtime/HJYY-Dev/checks/overnight-1222/w4-trades-exit-android.log)的三份本人、两份旁观者快照均通过经脉检查，七次转场均收到到达确认。服务端未见字段或消息顺序错误。
- [同一进程的连续采样](../runtime/HJYY-Dev/checks/overnight-1222/w4-entry-control.json)中，两端选角前各有一条上报。完成第一次门派转场后各有 14 条。华山原地保持 14 条。云梦从医谷到江南、回船、再到江南，每次多一条，最后为 17 条。最后一次切到安卓桌面仍加载成功，没有触发超时。
- 按两次设备时钟采样校正，云梦后三条上报约在加载完成后 1.06、0.40 和 0.32 秒。两端均未见脚本文件行号或调用栈。可以复现与切图相关的上报，无法把它归给具体函数，也不能凭数量判断旧异常是否再次出现。
- [历史切图](../runtime/HJYY-Dev/checks/m1d-visit/report-a-retry.json)也出现过每次多一条。移动、动作、切图和连续游玩共 23 份旧报告中有五种调用随加载次数增加，未确认因果。滚动日志会丢弃早期记录，不能把多份快照相加。

用[现有汇总工具](../scripts/script_report.py)可复核脱敏轨迹和时间间隔。保留每条记录，间隔不超过 50 毫秒的归为同一组。七份旧进场记录中六份为 12 条，一份为 13 条。[旧摘要](../runtime/HJYY-Dev/checks/m1g-tour/entry-report.json)保留了按文件的统计。
