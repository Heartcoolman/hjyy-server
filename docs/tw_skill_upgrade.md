# 台服 63.1.1.79 武学升级（server-only draft）

- `skill_force_equip_op.py:196–206,317–331` 取当前未锁的八个招式，再附绝学。按钮在有招式升级费用或绝学可升级时显示（231–280）。`skill_move_equip_op.py:118–121` 单发轻功列表。`skill_upgrade_handler.py:37–63` 发送 skill_quick_enhance(列表)。
- `common/skill_manager.py:19–88` 用当前等级、下一级费用、技能编号排序。没有下一级、角色等级不足或铜钱不足的技能不参与本次升级，继续检查队列中的其他项。校验请求后一次结算实际花费。重复、伪造或未解锁的编号仍拒绝。
- `skill_upgrade_handler.py:145–157` 经 rpc_skill_manager 分发 quick_enhance_all。成功数据按 `skill_force_equip_op.py:103–105,231–259` 和 `skill_detail.py:260–264` 返回 skills 映射。客户端按编号查有无变更，本服值取新等级。轻功页 146–154 还按 ID 显示动画。
- 绝学使用已有心得。共用模块 90–125 另有按物品计算的函数，但调用的 can_levelup 不在该类定义中，未见一键按钮确认消耗心得丹的证据，一键升级不自动扣丹。

## 手动使用心得丹

- 背包 324001 对应 stuff_button_config[53] 的「使用」按钮 61，`bag_new/stuff_func.py:1246,3411` 跳至武学。也可在绝学详情点心得「＋」。`skill_detail.py:390–395,726–749,779–788` 此处隐藏普通单项升级按钮，物品回执后重读心得。
- `juexue_use_tips.py:37–67` 取 SLOT_BIG_SKILL 和 juexue_enhance_items 的编号、每颗心得值。点击、长按均逐颗调用 `StuffService.use_stuff:1119–1125`，只传普通背包实例 ID。`imp_stuffs.py:14`、`stuff_service.py:219,318` 用 rpc_stuff_operation_back(1,错误码,{No:编号}) 通知本人，先送物品与技能属性。
- `avatar/skill_item.py:36,266–287` 的 exp 是个人持久字段。每颗换 10 点心得，按本门派的 big_skill_1 结算。`juexue_enhance_exp[1,1]` 首阶需 100，19→20 需 9460。recycle_stuff_items[324001] 确认 20 级，满级拒绝扣丹。
- 未见手动吃丹自动升阶的明文依据。本服长按用丹时，已积累的心得足够升满剩余所有等级即拒绝继续扣丹。
- 验收用初始华山，在武学中点「快雪时晴」→心得「＋」，11 颗点用 10 颗后按一键升级，预期 1 颗留存，绝学 2 级，修为另加 20。招式全满且已用尽丹时重新进入武学页面，一键按钮可能隐藏。
