# R5 副本进退和任务追踪（台服 63.1.1.79，server-only draft）

- 实体手机 R5 在 21:47:39 和 21:48:19 报 `_on_set_space_data` 参数不足。ClientEntity.py:43–44、87–89 对角色属性根替换只传旧值，imp_space_event.py:53 需要事件和数据。按 avatar/__init__.py:575、avatar/space.py:435、445–446 的本人字段，在创建角色实体时初始化 `space_data`，随后只更新其子键 `fuben_info`、`fuben_times` 及已有首领标记。次数仍来自已提交的掉落计数。
- 退本时手机记录了 OnSetSpaceData(quest_no, 0)。imp_space_event.py:60、466–485 与 common/misc.py:925–930 会查 spaces.s2040.quest 后读 is_critical_quest。表中没有 0。按 [网关 14 的删除分支](../../hjyy-server-research/M1_WORLD_AOI_SPEC.md#24-spacedata-的三种操作) 仅发 key，交给 player_avatar.py:268 和 imp_space_event.py:185 处理删除。缺少阶段行时保留上一有效阶段，例如 spaces.s2127.event[34] 引用的 15。
- mini_task_util.py:119 从 dungeon|场景|阶段 得到字面量 dungeon。mini_task_item.py:56、102 交给 task_service.py:101–111，发送 rpc_change_current_task([旧值, dungeon])。click_handler/dungeon.py:11–29 在副本中另发自动引导请求，外部读取回本入口。此标记不代表普通任务实例，不改任务存档。
- 本轮 5 次追踪请求均为 101 字节并记录 current/other_bytes，随后收到 bot_leader_start。未记录实参，不能据此认定原包内容。仅识别精确标记，校验原追踪和本角色的有效副本面板，其他请求保留原校验。复测时查 task_selection_shape 的 dungeon_panel 和 task_selection 的 dungeon。
- imp_space_event.py:185 在删除首领战斗键时调用 on_boss_quit_battle。首领退出战斗时同时撤掉场景键和角色属性子键，防止两个视图残留不同状态。
- 本机 Python 定向测试通过 69 项，覆盖五人本、十人本、金陵、缥缈录和普通任务追踪。另复跑其中 3 项检查脱敏日志和重登。尚待实体手机核对回本入口、任务栏和原报错。
