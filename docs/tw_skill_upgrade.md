# 台服 63.1.1.79 武学升级（server-only draft）

- `skill_force_equip_op.py:196–206,317–331` 取当前未锁的八个招式，再附绝学。按钮在有招式升级费用或绝学可升级时显示（231–280）。`skill_move_equip_op.py:118–121` 单发轻功列表。`skill_upgrade_handler.py:37–63` 发送 skill_quick_enhance(列表)。
- `common/skill_manager.py:19–88` 用当前等级、下一级费用、技能编号排序。没有下一级、角色等级不足或铜钱不足的技能不参与本次升级，继续检查队列中的其他项。校验请求后一次结算实际花费。重复、伪造或未解锁的编号仍拒绝。
- `skill_upgrade_handler.py:145–157` 经 rpc_skill_manager 分发 quick_enhance_all。成功数据按 `skill_force_equip_op.py:103–105,231–259` 和 `skill_detail.py:260–264` 返回 skills 映射。客户端按编号查有无变更，本服值取新等级。轻功页 146–154 还按 ID 显示动画。
- 绝学使用已有心得。共用模块 90–125 另有按物品计算的函数，但调用的 can_levelup 不在该类定义中，未见一键按钮确认消耗心得丹的证据，一键升级不自动扣丹。
