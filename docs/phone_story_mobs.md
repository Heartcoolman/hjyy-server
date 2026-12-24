# 玄沙舵手机联调，台服 63.1.1.79

- 手机在 15238 首击前未被索敌。81013、81015、81016 的位置同步只变朝向，81014 未发位置变化。15244 还剩 81026 时，多次点任务也没有接近玩家。
- tasks[15238,15256,15244] 的 special_monsters_no、pos 和 world 确认是场景 74 私有波次。monsters[81012–81020,81024–81026] 的 aggro_type=0、sight_range=15，原型 23108 的 200701 攻击半径为 4。billboard/monster.py:274 用类型 0 判断主动怪。
- common/ai_agents/server_nonavatar_agent.py:887,908 先用模板 run_move_speed，再取 model[model_id]，无值时 change_speed_with_move_mode 取 5。已核对 monsters_show 指向的 3431、3432、3433 在 model 与 model_all 均未填跑速。
- 本地只对以上三波的海船近战和精英使用既有警戒、追击、回位及攻击流程。限本人的可见任务实例。未还原围攻走位、联动或首领脚本，未改模板、玩家存档或奖励。待手机复测。
- 安卓副本拉开距离后，四怪的服务端位置已在攻击半径内，模型仍留在远处。tw_sync_events.json 的 ChangePos 为 0、FLAG_ALL|FLAG_INSTANT，sync/common/sync_change_pos.py:14 读取 pos 和 yaw 更新怪物物理位置。尝试在上述私有波次一次移动结束时校准，连续站桩攻击不重复校准。
- 手机重登后在 50607 看到 81022 受击只转向。tasks[50607,15248] 分别指向 81022、81023，monsters.ai_SM 为 xinhaichuan_boss_fsm、monster_jiaoxuewuweiyang_fsm。两者 aggro_type=0、sight_range=15、reservation_range=release_range=25，model[4192,4000] 无跑速。proto_monsters[23112].posi_skill 首项 300401 是金刀刹普攻，common_cd=2，hit_points[300401_1_30040101].length=8、height=(4,-4)。仅复用已核对的索敌、追击、首个普攻和回位。
- 一级 monster_attrs.HP_MAX=12 × 原型 100 × 模板 500 得到上限 600000，公式 HP 夹取当前值，不用模板 HP=0.8 替代血量上限。任务 50607 有助战 NPC 96005 云永望，npcs_fight_template 与 npcs_fight_faction 未找到该编号。缺实例倍率、助战输出及剧情触发依据，保留原始属性。
- 安卓实测金刀刹已追击并造成伤害，锁定条仍显示「無目標」。common/property_define/monster/combat.py 将 max_aggro_entity_name 定义为空字符串、全员可见。client/gui/controller/common/skill_locking_target_info.py:297 的怪物分支只读该名称。选中目标时与 max_aggro_entity_id 一起同步公开角色昵称，脱战或死亡时发空串。
