# 通用副本系统审计与协议验证

基线为 `691699a`，数据为台服 `63.1.1.79`。以下分开记录修改前的实体手机实录、客户端的直接证据和本机服务端的处理选择。新行为在实体手机或隔离安卓客户端复验前均为 `server-only draft`。

## 现场与根因

R5 的 `space_data` 根替换及退本时查询不存在的任务 0 在 R6 已无报错。保留子键更新与删除。R6 发生在现有两条路线补修之前。按北京时间合并 `catalog-fresh-sample/logs/{protocol,world}.jsonl` 后得到以下顺序。

* 羡鱼港 00:49:07–50（协议 16361–16769，世界 2617–2658）。到 595.46 附近停步，第二次导航才进机关。首次按压 21.884，21.885 撤提示，26.937 推进到阶段 32。27.515 拒绝跳跃终点后 6 次超距，32.062 第二次飞跃才落在 316.34、−207.86、579.23。两次普通跳跃的状态分别为 401→402→1170→2178→0 和 305→338→2114→0。落地通知后稳定高度比起跳处高 6.47 和 7.34 米，旧落地判断只认起点附近或少数屋顶。42.272 和 48.312 都回退至 −209.09。48.314 撤提示，48.372 才收到第二次按压。首次撤提示属正常交互，第二次丢失了有效凭据。
* 万劫山庄 00:53:19–48（协议 17637–17855，世界 2683 起）。沿斜坡约每 0.24 秒走 1.2 米，38.696 拒绝同步 20，39.323 后停在半空高度 −163.15。31 次超距、18 次纠偏。48.958 的到达位置拒绝发生在退出回场景 5 后，需保留迟到包防护。拒绝日志没存原坐标，不能称为原始字节重放。
* 两本入场只见 12 和 0 个怪物，没有副本 NPC。前者为提前加载的 3–11、20–22，与真实事件释放时点不符。可见性循环会重算怪物，但未投放副本 NPC，远波受半径影响，首领尸体未退出视野。

## 编码前核对的客户端约定

路径以 `hexm/client/` 为基准，表行以场景内序号为主键。真实表可证字段和边，客户端没有服务端算法的部分单列为本机处理。

* 导航由 `entity_new/component/state/state_navigating.py:1086–1115,1409–1453,1566–1651` 和 `task_navigate.py:172–182` 确认。匹配本场景 `navipoint.No=2` 的 position、qinggong_coordinate、qinggong_choice，核对正反向和边标记。start_local_move 后的 JumpDes(20) 含 graph、flag、anim_name=qfly、dest，stop_local_move 结束。`player_other/sync_jump.py:57–64` 读同四键。817 张导航表中 357 张共 4,326 条飞跃，15 本共 18 条。原来只认五个场景的部分点。用位置、场景、实例、时序和轨迹共同限制飞跃。
* `StateJump._report_state:260–268`、`__cue_jump_land:520–535` 与 `sync_main_player.py:42–69,119–123` 中，动作结束、接地通知与位置是独立消息。依据已校验起跳、下降、接地和稳定位置判定跨高度落地。旧包、未完成动作仍需超时回退，不能以一个落地标志授予任意位移。
* `mini_task_panel/click_handler/dungeon.py:11–24`、`bot_inst_service.py:35–68`、`imp_bot.py:23–34` 连接任务点击和操作。`state_navigate.py:37–102` 的 cid=0 无完成回调，固定半径与反复指向旧点会停在机关外。导航、触发机关、交互 NPC、打怪分别用 start_navigate、try_trigger_trap、try_interact_npc、start_kill_monsters，后者见 `state_kill_monster.py:28–38,86–113` 和 `state_yesu_kill_monster.py:27–38,84–101`。`state_pause.py:14–23,41–79` 在客户端计时，服务端重复等 5 秒会吞恢复通知。`space_event_handler_manager.py:331–357` 的 rpc_instance_finish_ui 属 UI 事件回调，正式本无该类事件。
* `imp_instance.py:140–151`、`npc_func.py:955–957`、`instance_service.py:166–196`、`subspace_select_dialog.py:195–224` 和 `common/consts/space_consts.py:23–30` 约定夜宿由蓝井开启。subspace_options[1] 不自动开窗。选房回执为布尔值和房间状态字典。按 imp_space_event.py:69–72,456–464 补 yesu_select_house_key（房间到玩家）与 _ex（房间到状态和玩家列表）。只等待实际参战成员，保留断线者与显式退队的区别。
* 23 处 interactPointStuff，另有 s2085.event[21] 指向不存在的 7。15 个火堆以 ai_mode=6、ai_event=11、ai_para 关联事件 57–61。components 与 com_change 的 23_1、com_initiative[2301] 对应点火 1 秒、状态 3。`interact_com_service.py:756`、`imp_interactcom.py:49` 对应三参 change_state 和整数回执。接近即点燃绕过了真实交互。其余八处无 ai_mode。
* 321 个 NPC 落点有 238 个 is_loaded=1。`local_npc_manager.py:446–457,548–630`、`worldm.py:2478`、`common/misc.py:2283–2296` 区分 25 个客户端本地对象。按 `net/entities/npc.py:36–47`、`battle_npc.py:32–57` 和 npcs.is_battle_type 投放其余角色。交互依据 `npc_talk.py:389,1147–1158`、`battle_npc_service.py:25–35` 和 `npc_manager.py:24–27` 的按钮、身份和禁止点击字段。
* `engine/client/AsioGateClient.py:306–316`、`entity_manager.py:1014–1045,1144–1181` 与 `select_target_service.py:57,301–313` 决定创建、销毁、清除选敌。按实例和子场景隔离对象，视野变化不能改变施法距离。死亡显示时长见 `sync_die.py:66–68,374–384` 及 proto_monsters.death_remain_time，退场后保留击杀记录。首领由 fuben_rewards.boss_no 和 WAIT_KILL→BOSS_REWARD 的关系识别，双首领共一笔奖励的依据是 s2127.event[81]→[68]。
* `scene_info.child_ins_no`、`subspace_options[1].room*_no`、子图 monster[1..5] 和 npc[1] 指向 2051–2055。按 `engine/client/ClientEntity.py:240–250`、`player_avatar.py:295–307` 切图。`npc_func.py:982` 从出口请求 subspace_back_parent_space。按 `npc_manager.py:342–349,405–421` 校验可点击范围，dialog_distance 只用于气泡。另计子图 2051 的 89_1 后共 24 处交互物。
* `select_target_service.py:301,313`、`skill_helper.py:139–283,547,565–573,656` 和 `common/combat/combat_net_info.py:115–153,192–204` 对应选敌、技能开始与命中。伤害按 skill_panel、skill_dmg、hit_points 和模型碰撞体校验。`entity_new/monster/monster.py:295,348–349,438,516`、`billboard/monster.py:278` 读取血量、进战与反向仇恨。怪物表提供 aggro_type、sight_range、aggro_height_check、release_range 和 reservation_range，原私有副本跳过主动仇恨。`imp_space.py:250` 与 `imp_instance.py:105,224` 处理掷点、邮件与奖励上限。
* `imp_space_event.py:53–84,185–198,242–261,376–377`、`common/misc.py:614–635,667–675`、`world/space_event_handler_manager.py:59–128` 先解析 space_events_ 后的事件序号，再查父图的 event，按 effective_scene 过滤。只有动画在本批直接下标取 value 的 No 和 id。No 是 anim_id，id 是交回 cutscene_manager.py:308,620 的回调标识。`imp_cutscene.py:23–32` 声明标识为字符串。对话 10、墙 7/8、音效 48 和结束 2 读本地行，按序号发送，详见 :226–245,264–307。未配置 anim_id 或 dialog_id 的空节点不能下发虚构的 0。
* 16 共 40 行。35 行有 tele_des、tele_face、tele_delay。客户端 :309–318 立即 local_change_pos，不能只更新客户端，也不能先通知再延迟接受位置。按表延迟后在同一玩家锁下同步服务端位置和消息，切图与重连不重复执行。另 5 行只有 trap_no_created，激活入口即可。战斗墙由 `boss_in_battle_编号_落点` 的增删驱动，见 imp_space_event.py:420–440。结算倒数为 `forsee_space_events_序号`，value 含 delay 秒和 time 起始时间，见 handler :452–502 与 dungeon_leave_back.py:2260–2276。
* 26 和 50 分别应发 `rpc_instance_create_effect(instance_name_anim)` 和 `rpc_space_popo_event(事件序号)`，见 imp_instance.py:18–27,153–178 与 player_popo_text。天气和时辰为本人 weather.current_weather、weather.fuben_shichen，见 common/property_define/avatar/weather.py:14–16 与 weather_service.py:103–136,162–164。38 的 ai_event_arg 没有客户端事件处理器，归档中没有直接执行 NPC 行为树的回执。保留其可证的后继、延迟与关联行为，不杜撰动作。
* `common/consts/trap_consts.py:4–12` 依次定义 0 普通、1 交互、2 通知、3 事件、4 移动、5 本地、6 定点传送、7/8 编辑器普通与交互。15 本实用缺省、0、1、3、6。`net/entities/trap.py:35–57`、`entity/trap/heighttrap.py:21–65` 用 No 查场景落点特效和传送坐标。按 is_loaded 和 trap_no_created 激活，always_live 表示持续可用，不等于开局创建。传送每人进范围一次，3 由事件 54 触发。半径与高度用表中 radius、height，边界按本机圆柱判定。imp_instance.py:125–138 两参均为字符串，simple_interact_ui.py:20–31,68–92 在 jiaohu_shijian 读条结束后才发一次按压，再关闭唯一面板。复核提示与玩家、实例、位置及活动状态。
* monster.jinzhan_chufa_event（14 行）和 events_triggered_by_hp（25 行）是独立入口。羡鱼港怪 20、30、70 分别触发 105、10、112。绝情探谷怪 17–19 触发 52–54。血量阈值表同时用 0.4–0.7 和 50、60 表示比例与百分数，本机按区间归一，击杀跨阈值同样触发。WAIT_KILL 的 is_quest_updated 和 trap_no_created 必须等击杀条件达成，例万劫山庄事件 35 先杀满十只再开放机关 3。不能先开放下个首领或直接桥接无前置节点。
