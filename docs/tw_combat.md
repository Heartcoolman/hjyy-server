# M2d 台服战斗契约（63.1.1.79，server-only draft）

- 只在本机读取台服导出表。先用 `@monster 场景 刷点` 或 `@reservation 5 区域` 放出一只实表怪物。
- `monster` 与 `reservation` 为不同编号空间。后者只在表中固定中心放一只，使用表中复刷时间。
- `combat_skill_begin` 只登记主技能、连段、目标、资源与冷却。命中由 `combat_hit` 另行验证。
- 客户端 `skill_helper` 发起时先取序号再加一，命中和结束使用递增后的序号。命中点按技能与表中完整键去重。
- 审核同场可见实体、生命、距离、技能等级与控制效果。忽略上报的坐标、伤害、命中结果与客户端时间。
- 怪物按 `formula_monster` 计算生命和攻防。伤害及治疗由技能成长、命中占比和台服公式共同计算。
- 根属性以子项掩码投影。先发目标生命，再发攻击者 `BehitPacked`，最后发死亡事件、移除和按表刷新。
- 击杀按怪物实体编号唯一结算。当前表能核对任务击杀条件，`drop_ascription` 只表示归属，不能据此发物品。
- 玩家死亡将零生命和 `base.dead_client_info` 一起持久化。重登入保留死亡，避免恢复为满血。
- `revive_inplace` 从背包扣除 `dead_revive[1].i_revive_item`，按表恢复生命、内力和无敌时间。
- `revive_nearest_place` 读取本场景出生点。两种复活只接受死亡角色，重复请求不再消耗。
- 关键依据为 `combat_net_info(2)`、`skill_helper`、`hit_server`、`sync_die`、`dead_page_new`、`revive_consts`。
