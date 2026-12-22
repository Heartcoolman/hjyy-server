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

- 序章的 15238、15256、15244、50607、15248 各按任务表的 special_monsters_world、pos、yaw 与 live_time 投放。
- monster/task.py:14 的 task_data.task_id 绑定任务实例，序章无刷点 serial_id，沿用客户端缺省值 0。
- task_checker.py:146 以 kill_special_monsters_num[怪物编号] 判定进度，重登只恢复未击杀者。
- 任务怪单独放在接取者的视野内，超时清除，离开场景时销毁，回场按尚未完成的进度恢复。
- skill_helper.py:807 经 combat_magic_field 发 15 项 MFCreateNetInfo。云梦 320 的 320001 按目标定点施放。
- trigger.py:450、457 的 interval_list 是相对起点的绝对时间，半径、伤害占比和冷却修正来自 magic_fields。
- 法术区域的命中键由 common/combat/hit.py:18 转到 skill_misc.py:60 的 magic_fields 查找。
- 角色元素攻击和技能附加元素伤害均为零时，元素项为零。非零时须有 school_c_pro_atk，缺表拒绝施放。

- avatar/skill_item.py:63 的 COST_MP 先套技能、角色与减耗增益，再向上取整。hit_consts.py:6 固定命中点等级为 1。
- 普通野怪未查到通用奖励数量表。序章部分怪物缺追击速度，只做原地反击，未加入未核实的助战伤害。
- 以等级、原型和模板相乘时，两个金刀刹模板得到 600000 生命，仍需核实实例修正和剧情助战。
- scene_info.entre_add_buff 在 74 载入强化 31188，在 2104 载入标记 30321。两者换图移除，死亡只保留 30321，重登按当前地图和生死状态重建。
- buff_service.py:200 只展示 show=1。两种入场效果均为 2，只参与会话计算，不改变持久属性或额外发送图标。
- formula_player 的 RATE_UP_FINAL 上限为 4。31188 的 RATE_UP_FINAL=100 作为 BUFF_RATE_UP_FINAL 输入，未再叠加图中未引用的 RATE_UP_FINAL_REAL。
