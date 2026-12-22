# 沧海初章战斗（台服 63.1.1.79，server-only draft）

- `tasks[15405]`（index20#0）是 15404 的后继。门派 6、场景 23、special_monsters_world=23，只需击败 24050 一次。按 special_monsters_pos、yaw、live_time 生成一名敌人，存活 600 秒。
- `state_navigate.py:1359–1417` 从进行中的本人任务读取分组位置、场景和未完成数量。`monster/task.py:12–14` 用 task_data.task_id 绑定任务实例。`task_checker.py:146` 按模板号核对 kill_special_monsters_num。
- `state_kill_task_monster.py:17–65` 等待目标实体创建，收到计数变化后重新检查目标。只通知实际增加计数的击杀。交付任务才按表给经验 70、铜钱 1700 和本门派装备 105601。
- `spaces.s23.npc[116]` 的 15227 与战斗目标同位置。`common/misc.py:2283`、`local_npc_manager.py:583`、`task_hide_npcs[15404]` 说明对话角色由客户端管理。服务端只在本人任务视野中生成敌方颜笙。
- `monsters[24050]`（index38#76）和 `proto_monsters[10019]` 沿用已有 1 级公式。create_monster_level_mode=1 的修正方式在客户端任务脚本中未见，未推算玩家等级倍率。
- `skill_panel[(6,0)]` 指向 601。`skill[601_1…603_1]`（index123#20）依次连段，602、603 的 main_skill=601，成长取 `skill_dmg[601_等级]`（index61#0）。
- `skill_helper.py:547,656` 上报实际连段和命中键，`hit_consts.py:6` 固定命中点等级为 1。60101、60201、60301 取 `hit_points` 的前方矩形，60302、60303 为单目标。只接收真实上报，不补发额外命中或附加状态。
