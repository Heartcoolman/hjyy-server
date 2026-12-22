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
