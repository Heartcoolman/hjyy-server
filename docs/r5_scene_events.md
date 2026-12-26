# R5 场景通知（台服 63.1.1.79，server-only draft）

- SelectTargetService._close_select:301、_show_select:313 都发送 combat_change_target。R5 入口处先清空再选择，紧接着与 406006 对话。日志没保留目标 ID。本地服仅识别当前视野与场景均存在的普通 Npc 为非战斗选择，不转为攻击目标、不代替对话校验。
- main_player.py:289–292 和 sync_levelup.py:15 对应 Levelup(39)、No=44。服务器在实际升级提交后已向旁观者发送一次。客户端回报只识别这一个匹配格式，不再广播，不接受客户端指定特效。
- world_common_trigger_class:96–246 的进图及进入范围通知无回执。金陵 trigger 133 的三个流程有独立前置条件。羡鱼港入口 spaces.s5.npc[24] 对应 406006，trigger 394 只接受半径 2，process 875 的 status 375 活动截至 2022 年 5 月 20 日。
- 只对表中存在的被动通知区分“无条件匹配”和非法请求。保留冷却、距离、活动时间和目标校验。近距离上报前后两帧分别相距 2.126 和 1.538，不能用后一帧让前一次操作通过。诊断仅记场景、模板、半径和距离，不保留实体标识。
