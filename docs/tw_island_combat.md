# 沧海初章战斗（台服 63.1.1.79）

- `tasks[15405]`（index20#0）是 15404 的后继。门派 6、场景 23、special_monsters_world=23，只需击败 24050 一次。按 special_monsters_pos、yaw、live_time 生成一名敌人，存活 600 秒。
- `state_navigate.py:1359–1417` 从进行中的本人任务读取分组位置、场景和未完成数量。`monster/task.py:12–14` 用 task_data.task_id 绑定任务实例。`task_checker.py:146` 按模板号核对 kill_special_monsters_num。
- `state_kill_task_monster.py:17–65` 等待目标实体创建，收到计数变化后重新检查目标。只通知实际增加计数的击杀。交付任务才按表给经验 70、铜钱 1700 和本门派装备 105601。
- `spaces.s23.npc[116]` 的 15227 与战斗目标同位置。`common/misc.py:2283`、`local_npc_manager.py:583`、`task_hide_npcs[15404]` 说明对话角色由客户端管理。服务端只在本人任务视野中生成敌方颜笙。
- `local_npc_manager.py:730–801` 在本地生成对话实体及其 ID。`battle_npc_service.py:25–35` 也会上报这份 ID 和编号。只根据任务、门派、场景、距离识别这类通知，不赋予服务端实体身份、交付权限或奇遇资格。
- `imp_tasks.py:385–387` 发送删除通知时，`local_npc_manager.py:166–176,312–328` 同步调用 `task_service.py:1822–1836` 读取 tasks_finish_map。先发该任务的完成标志与状态 4，再通知，再移除任务和显示奖励。15404 隐藏 15227，15405 交付后重新显示 15227、15228，15406 才删除 15227。
- 独立安卓已从序章进入沧海并击败颜笙，交付前后经验增加 70，铜钱 23500 到 25200，背包新增一件回风袴。首轮战斗时仍有对话按钮，新时序须复验。
- `monsters[24050]`（index38#76）和 `proto_monsters[10019]` 沿用已有 1 级公式。create_monster_level_mode=1 的修正方式在客户端任务脚本中未见，未推算玩家等级倍率。
- `skill_panel[(6,0)]` 指向 601。`skill[601_1…603_1]`（index123#20）依次连段，602、603 的 main_skill=601，成长取 `skill_dmg[601_等级]`（index61#0）。
- `skill_helper.py:547,656` 上报实际连段和命中键，`hit_consts.py:6` 固定命中点等级为 1。60101、60201、60301 取 `hit_points` 的前方矩形，60302、60303 为单目标。只接收真实上报，不补发额外命中或附加状态。
