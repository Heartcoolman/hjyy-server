# 台服 63.1.1.79 武学栏与新技能提醒（server-only draft）

- `skill_panel_new.py:582,1473,1522` 注册普通技能按钮。和平时隐藏，进入战斗或手动战斗后显示。
- `combat_service.py:451,461,486,504,511,554` 按普攻进入 5 秒手动模式。客户端负责计时，用 `rpc_report_manual_combat(bool)` 报告进出。
- `other_avatar/combat.py` 的 `combat.in_manual_battle` 掩码 4，仅表示外观状态。仇恨、坐骑和消耗仍由实际战斗决定。
- `unlock_buttons` 的 Button_skill_1…8 按等级 2、4、6、8、21、23、26、29 解锁。`Button_fly` 另有前置任务 15244。
- `function_unlock_service.py:20,138,159,165` 取本门派 `skill_panel` 非零等级的默认技能，按等级提示，键为技能编号加 100000。
- `skill_new.py:85,107` 关闭提示后由 `gameplay_opening_service.py:165,173` 发 `rpc_gameplay_open_one(int)`。只确认实际可用的项目。
- `avatar/gameplay_opening.py:13` 的 `has_open` 是本人可见的持久字典。整数键标记已读，不发奖励、不推进任务。
- 普通功能按 `gameplay_opening_service.py:80,117,130,154` 核验 hide、level、need_task。限时活动另需核对时间规则。
- `skill_force_equip_op.py:118,138,172,212,317` 在临时列表交换已解锁武学，保存时 `skill_slot_confirm` 提交整个槽位列表。
- `skill_panel_consts.py` 武学槽为 1、2、3、4、6、7、11、12。`skills.py:169` 与 `skill_item.py:126,130` 还校验面板等级、学习等级及主技能。
- `skill_panel_handler.py:44,53` 和 `imp_skill_panel.py:14` 以 `rpc_skill_manager('slot_confirm', err, {'__slot': list})` 同步最终布局。
- `common/errcode.py` 声明非法交换 10100、等级不足 10101。失败返回服务器旧布局。修为、升级和冷却均跟随技能编号。

## 序章临时技能（台服 63.1.1.79）

- `unlock_service.py:67–88,211–235` 的 `is_unlock_widget` 将常规解锁与 `_check_xinshou` 取并集。按本人 `base.school` 取 `xinshou_info`，当前场景和按钮分别属于 `space_no`、`unlock_button_list`，本人已完成 `unlock_task_no` 且未完成 `lock_task_no`。九条数据均为场景 74、任务 15236 至 2118 前。关山（10）无此行，不能借用其他门派配置。第 237 行的门派体验仅用于地图 44。
- `skill_panel_new.py:582–597` 将普通槽、绝学、飞行技绑定到 Button_skill_1…8、Button_skill_ko、Button_fly_skill_1。`avatar/skills.py:169–174,346–368` 在等级未开放的槽位取 `skill_panel[(门派, 槽位)].default_skill`。当前安卓实测 1 级武当完成 15236 后显示技能并发送 combat_skill_begin，旧服回复 locked_skill。
- 据此仅允许对应默认技能在施放时临时通过原始技能和当前槽位的等级检查。保留已学、资源、冷却、目标校验，沿用原施放响应。不改等级、已读、换槽、永久解锁或存档。临时施法规则仍需安卓复验。
