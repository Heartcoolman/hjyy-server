# 玄沙舵手机联调，台服 63.1.1.79

- 手机在 15238 首击前未被索敌。81013、81015、81016 的位置同步只变朝向，81014 未发位置变化。15244 还剩 81026 时，多次点任务也没有接近玩家。
- tasks[15238,15256,15244] 的 special_monsters_no、pos 和 world 确认是场景 74 私有波次。monsters[81012–81020,81024–81026] 的 aggro_type=0、sight_range=15，原型 23108 的 200701 攻击半径为 4。billboard/monster.py:274 用类型 0 判断主动怪。
- common/ai_agents/server_nonavatar_agent.py:887,908 先用模板 run_move_speed，再取 model[model_id]，无值时 change_speed_with_move_mode 取 5。已核对 monsters_show 指向的 3431、3432、3433 在 model 与 model_all 均未填跑速。
- 本地对以上三波的海船近战和精英使用既有警戒、追击、回位及攻击流程。限本人的可见任务实例。未还原围攻走位、联动或首领脚本，未改模板、玩家存档或奖励。甲板三波修复后待手机复测。
- 安卓副本拉开距离后，四怪的服务端位置已在攻击半径内，模型仍留在远处。tw_sync_events.json 的 ChangePos 为 0、FLAG_ALL|FLAG_INSTANT，sync/common/sync_change_pos.py:14 读取 pos 和 yaw 更新怪物物理位置。在上述私有波次一次移动结束时校准，连续站桩攻击不重复校准。
- 手机重登后在 50607 看到 81022 受击只转向。tasks[50607,15248] 分别指向 81022、81023，monsters.ai_SM 为 xinhaichuan_boss_fsm、monster_jiaoxuewuweiyang_fsm。两者 aggro_type=0、sight_range=15、reservation_range=release_range=25，model[4192,4000] 无跑速。proto_monsters[23112].posi_skill 首项 300401 是金刀刹普攻，common_cd=2，hit_points[300401_1_30040101].length=8、height=(4,-4)。仅复用已核对的索敌、追击、首个普攻和回位。
- 一级 monster_attrs.HP_MAX=12 × 原型 100 × 模板 500 得到上限 600000，公式 HP 夹取当前值，不用模板 HP=0.8 替代血量上限。任务 50607 有助战 NPC 96005 云永望，npcs_fight_template 与 npcs_fight_faction 未找到该编号。缺实例倍率、助战输出及剧情触发依据，保留原始属性。
- 安卓实测金刀刹已追击并造成伤害，锁定条仍显示「無目標」。common/property_define/monster/combat.py 将 max_aggro_entity_name 定义为空字符串、全员可见。client/gui/controller/common/skill_locking_target_info.py:297 的怪物分支只读该名称。选中目标时与 max_aggro_entity_id 一起同步公开角色昵称，脱战或死亡时发空串。

## 本轮验收
[本机证据目录](../runtime/HJYY-Dev/checks/phone-play/)含以下记录。手机通过家庭 Wi-Fi 接入。离线安卓运行同版台服客户端，甲板和首领用独立数据库复现任务与手机实际位置，屋顶用断线存档副本。未向手机服写入测试位置或替玩家提交任务。
- 手机首次进场完成 18 步、击杀 12 只怪。退出后原角色重登，版本 300 接续 50606。第一次点任务拒绝越过路线并恢复到上个屋顶。第二次正常起跳，触发区、落点、剧情后完成交付，进入 50607。见 [重登记录](../runtime/HJYY-Dev/checks/phone-play/phone-rejoin.jsonl) 与 roof-start、roof-flight、roof-handoff 三张安卓截图。飞跃回归见 flight、stranded、slope 的 before/after 日志。
- 安卓甲板 15238 由白名变红名，四怪在玩家出招前发起攻击，退开后继续追击，反击后四项均为 1/1。见 before-name5、check-motion、motion-red、motion-clear、motion-retreat、motion-kills 截图及 emurun-motion.jsonl。回归见 mobs、loaded、sight、sync、camera、billboard 的 before/after 日志。15256 和 15244 本次只做回归。
- 安卓在非战斗状态手动切换慢跑、快跑再切回，界面和两个属性同步。见 run-before、run-fast、run-slow 截图、emurun-run.jsonl 和 run-mode/。临时模式不覆盖手动偏好。手机原始未处理请求见 run-mode/phone-before.jsonl。
- 武当 422 结束后接 401 已从手机重登日志确认。见 phone-combat/ 和 phone-rejoin.jsonl。另有连续普攻冷却、翻滚距离拒绝，尚未按帧核实。药品点击添加已有请求，武器穿戴确认待处理。
- 50607 的手机原始记录中，首领 116 次位置消息只有一组坐标。安卓独立副本从相距 14.61 米开始，玩家全程未出招，金刀刹主动追击并伤人，后退后再次靠近，记录到 31 组坐标。见 jindao-phone-before.jsonl、jindao-emulator-after.jsonl 及 jindao、target 两组 before/after 日志。
- 对比 [原来显示无目标](../runtime/HJYY-Dev/checks/phone-play/jindao-attacks.png)、[显示角色名](../runtime/HJYY-Dev/checks/phone-play/jindao-name-fixed.png) 与 [后退后追来](../runtime/HJYY-Dev/checks/phone-play/jindao-name-retreat.png)。仅验证首领首段索敌、追击、攻击、目标名。后续 15248 仅做回归。手机断开后更新服务，重启前后数据库与版本 465 备份一致，见 jindao-save-check.log。
- 60 万血仍未解决。spaces.s74.npc[77] 注明云永望助战，npcs_fight_special 也无 96005，boss_stage 无这两个模板。31188 的伤害加成已有公式上限。现有资料未确认助战伤害、血量修正和教学转阶段，不能以当前输出认定可通关。查表与脚本常量记录见 jindao-data.log、jindao-all-references.log。
- 全量测试期间，副本奖励测试可能在客户端收到切图前确认位置，重复复活测试可能先收到属性同步。分别改为等目标切图、核对属性包并验证血量没有再变。失败记录见 jindao-full.log、latest.log，定向复测见 arrival-after.log、revive-after.log。
- [最终全量测试](../runtime/HJYY-Dev/checks/phone-play/checked.log) 1198 项通过。board-results.log 仅分离插在测试名和结果间的缺表警告，原文保留在完整日志中。

## 云永望出场
- tasks[50607] 的 battle_npcs_world=74、battle_npcs_type=(3,)、battle_npcs_no=(96005,)、battle_npcs_num=(1,)，位置 (39.4, -25.7, 69.99)、朝向 -2.28、存续 600 秒，与 81022 同一任务同一时限。spaces.s74.npc[77] 标注「云永望助战」，is_loaded=0，采用任务行坐标和朝向。npcs[96005] 的 is_battle_type=1、forbid_to_click=1，npcs_show.model_id=14659。
- net/entities/battle_npc.py:26,41,54 根据 No 创建战斗 NPC。property_define/npc/__init__.py:28,30 公开 No 和 serial_id。与其他任务生成实体一样用默认序号 0，限本人任务视野，绝不作为敌方击杀目标。手机 50607 日志未见此实体。
- common/property_define/battle_npc/skills.py:16,31 按 No 查 npcs_fight，再取技能列表或原型。台服二进制表和字节码同名查找均未命中，npcs_fight_template 也无此编号。只补可验证的出场和移除，未推定攻击、仇恨分担或阶段扣血规则。
- 安卓实测首击后生命 599958/600000，旁边却显示 0.0%。client/gui/controller/common/common_hp_bar.py:1221 的 cal_hp 先执行 hp / max_hp 再乘 1000，Python 2 对整数截断。common_prop/attr_base.py:14–15 的 HP_MAX、HP 均公开。只把怪物对外的 HP_MAX 编为双精度值，服务器计算仍用整数。
- [云永望出场与百分比修复前后对照](tw_yun_assist.md)。已在安卓独立副本验证两项显示，仍缺助战输出与寿宴通关依据。
