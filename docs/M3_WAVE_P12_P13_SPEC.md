# P12 与 P13 契约（台服 63.1.1.79）
以 1d4e56f 为基线。仅本地归档与临时库，均为 **server-only draft**。按[审计 §三、四、五](lv1_129_post_p11_gap_audit.md)逐条取 A 和停工范围，排除 B。全量结构化来源为同次审计的 audit_findings、audit_calls 与 exported_tw_data 的表索引、属性及 RPC 目录。
## 静态复核
- [锁文件](../data/tw_supplements.json)新增 42+52 张二进制表和 4 张脚本表。脚本 main_task_chains、npc_task_blackboard、rewards_switch_index、world_common_new_status_state 分别为 dict_data、tagged、module_vars、dict_table。最后一表 status_state 是空列表。禁用空刷新表、两张 UI 表和缺奖 350112。
- 逐个重新解析 233 个相关字节码模块，936 处直接调用和 15 处下行声明与全量扫描一致。包括核心 87 名 101 处、停工与面对面交易 656 名 819 处，以及节日候选 16 处。目录 6,787 名保持只读。其余 20 条核心请求限定所属模块、catalog 条件和精确签名。
- A 类 107 名排序后逐行 UTF-8、末尾换行的 SHA-256 为 `28bb2b4aa376855272db2921c37d13709c781e7e7ac801164e1779dd8ac05640`。56 张表同法为 `62e6252cdeb5b8825336df55c4ddd48c1e59f825212f4ebd02975e786304bea0`。逐项位置、参数数及字段见审计和各实现注释。
## 核心请求
- B1 共 32 条。sale_service_base.py:93/97/101/110 与 market_service.py:25、peddler_service.py:19 组成两套 pub_purchase(4)、end_pub_purchase(2)、pub_sell(6)、get_pub_reward(1)。alarm_clock_setting.py:181/195 两开关各 1，money_exchange_service.py:40 银两兑换 3，water_space.py:211 潜水 1。
- pick_stuff.py:255–261 宝石转移 3 个位置参数。net_rpc_helper.py:26–33 消费 callback，imp_rpc_helper.py:33–38 换成 callback_id，回 rpc_helper_from_server(Int,Dict)。life_equip_panel.py:260 取 life_suit_unlock_cost，只有首格免费。shenbing_sale_setting.level_condition 为 109。
- B2 共 29 条。sync_server_skill.py:21,568–569 和 monster/sync_skill.py:12、battle_npc/sync_skill.py:9 生成 combat_avatar_hit、combat_monster_hit，仅关键字 d。magic_field.py:1035 的 mf_hit 为 a,d，1110–1113 的 mf_finish 与 1158–1160 的 mf_effect 均为 data。component/core.py:239 的 mf_hit_none 为 2 位。fellow_states、inst_states 的 state_pause.py:52/49 离开暂停各 0 位。命中、结束、救援和结算依赖服务端已有状态，客户端输入不授予伤害或奖励。
- B3 共 46 条。misc_service.py:121 保留 rpc_chiji_gauanzhan_equips(1)。friend_service.py:114/207 转发 friend_add_enemy(pid,hostnum)，wanfa_optimize_service.py:517–519 的 rpc_guild_sit_set_aoi_num 为 1 位。只用 match_param_multi 低阶有效配置，帮派身份和余额由本地库校验。
## 节日
- Avatar 属性来自 common/property_define/avatar/__init__.py:1186 的 activity_open_info（4，公开、非持久）。603/1021/1060/1189 的 festival_shop_data、festival_rebate_data、festival_activity、festival_commit 为 10（本人、持久）。独立测试副本的 GM 窗口扩展须单独注明，不能写进存档或冒充原字段。festival_service.py:1436–1445 读 activity_info.festival_signin[play_no] 的 signin_day、reward。
- festival_sale_service.py:296/298 的 rpc_festival_shop_buy(shop_id,stuff_index,stuff_count[,other_data]) 对应 imp_festival_shop.py:11 的 Int,List。成功 data[0] 为 [stuff_index,count]（:315）。:21/25/29 分别为返利 Int,Dict、商城公共 Dict 和热度 Int,Dict。
- festival_service.py:1433 签到(play_no,day_num)，:1120 接任务(cycle_task_num)，festival_activity_manager.py:530 领奖(mode_id)。imp_festival_activity.py:158/27/35/16/235 依次为签到 Int,Dict、接任务 Int、完成任务 Int、新年 Int、事件 Str,Str,Int,Dict。
- festival_exchange.py:185、festival_winter_exchange.py:329、festival_taqing_new_task.py:374、festival_rebate_service.py:96 各 2 位，festival_popo_service.py:19 合成 5 位。部件依赖必须有实表映射，展示项不作为奖池。入口 23/60/70/80/82 引用缺号，禁止补造。禁用未实现插件和表达式求值。
- 时间读取来自 festival_activity_util.py:68/172、festival_activity_manager.py:226/235/978、festival_service.py:744–746 及 festival_sale 的上下架时间。仅独立模板接收测试窗口，保留未命中的原逻辑。
- 节日环任务复用 task_service:562/1063/1160–1161/1518，task_checker:230–235/246–247，imp_tasks:335–356。按 tasks 的 finish_npc_no、event_npc_no、target_position 分别核对服务端位置。6056 祭拜需要 408061 的 use_time 和动作回执。60419 对应奖励 43072。SERVER_DRAFT_POLICY 只发明确物品和权重，未解析的 exp_id 不换算经验。
- festival_activity_shop_service:1218–1222/1252–1261 用 zxtx_stuff_no 与视图表展示已得物品。普通开匣依赖 stuff_items.item_box 与 rewards.random_stuff_list。datam_misc:675–685 的 reward_provide_type 另有进度机制，缺完整条件时拦截。festival_high_token_rebate[190].coin_stuff 只累计实际掉落。festival_box_sale_tab:485–507、avatar/stuffs:295–324 按包裹与 end_time 识别过期珍币。
- 整包商品以 related_box_num 指向的 fixed_stuff 为准。例 3026002 的 532602 对应 3302602，固定开出 100 个 532601。立即开匣的 auto_use 必须与数量及内层 item_box 一致，整包沿用单只的进度限制。
- rewards[70985/70781].gamescore 含货币 25，money_consts:38/224 对应 base.token_hongfu，player_base:139 声明整数、默认 0、权限 10。点数与商品在同一事务结算。
## 停工与集成
- 652 条加 rpc_{launch,cancel,receive,reject}_face_deal(5) 均有 C2S 证据。656 名指纹 `afcf122d332c0f2cb853677a574fd86552ad9251691df3f4cba2a40cbed922ed`。逐名按全量调用位置和关键字核对，现有业务优先。homeland_contract.py:66 为 2 位加 flag，亦有 2 位调用。treasure_single.py:390 为 1 位加 pos。_homeworld_apply_saved_model 仅在此模块特许。
- homeworld_apply_model(1/3)、homeworld_enter_space(4/5)、reversi_publish_invite_msg(0/1) 保留各形态。所有停工请求仅发送已声明的提示与必要回执，记 frozen_feature_rejected，不入存档、不建房。14 个修习一场景及 130 级以上入口按开服上限检查。
- 各轨独占同名 service、imp、sync 与定向测试，sync 暴露 ROOTS、restore(data)，有既有嵌套项时另提供 extend(schema)。各 imp 声明 ROUTES，处理器形参 (session,name,args)。集成阶段统一接入注册表、权限、World 生命周期、GM 与迁移 015–017。
- 角色资产用玩家锁与 change_locked 的 extra_commit，在同一 SQLite 事务内校验账本并提交，提交成功后方可通知。实例批次、版本、转场决策等本地规则标记 SERVER_DRAFT_POLICY。无来源的协议和奖励不得补造。
