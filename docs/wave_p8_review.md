# Wave P8 / Playtest R3 最终审查（2026-12-26）

**server-only draft**。仅在本机 Python 和环回环境验证，未操作安卓、实体手机、原客户端或已有存档；所有玩法仍待台服 63.1.1.79 实测。
七分支按 base、A、B、C、D、E、F 以 `--no-ff` 合并，基线 `31cb3be`；共享接线和审查修复另行提交。
## 锁表与路由
六组 APFS `cp -cR` 克隆逐文件 SHA-256 一致且无软链接：`tw-typed-p8-mingge` 6、`tw-typed-p8-xingzhen` 42、`tw-typed-p8-achieve-book` 22、`tw-typed-p8-social` 37、`tw-typed-dungeon-flow` 16、`tw-typed-r3-misc` 1，共新增 124 张。完整表名与摘要见 [锁表清单](../data/tw_supplements.json)。
当前 74 组、812 张补充锁表、242653 行，完整加载目录 907 张表；`prepare_tw_supplements.py --check` 通过且无需重建。
全部 `imp_*.py` 加载为 629 条 live C2S，较基线 517 条净增 112；重复 0、签名不匹配 0、新增索引缺失 0。路由审计 保留完整清单。
**历史例外**：全库有 28 条已审阅间接调用不在 `rpc_names.json`，由 Registry 的客户端动态调用规则核验；并非 P8 新增。遵守禁止修改该文件的要求，不能声称全库索引零缺失。
- `imp_bot_leader`（2）：`bot_leader_start`, `bot_leader_stop`。
- `imp_p8_achieve_book`（10）：`achievement_get_reward`, `chat_use_custom_show`, `chat_use_custom_show_extra`, `rpc_finish_read_book`, `rpc_sort_yayun_group`, `rpc_yayun_reback_event`, `rpc_yayun_show_refresh`, `show_achievement`, `tianjige_get_friend_achievement`, `yayun_bitch_buy_jinfangxiu`。
- `imp_p8_mingge`（13）：`character_add_ability_point`, `character_confirm_yushe`, `character_confirm_zidingyi`, `character_equip_face`, `character_equip_talent`, `character_finish_new_progress`, `character_reset_ability_point`, `character_reset_value`, `character_show_faces`, `character_talent_swap`, `character_unlock_talent`, `rpc_npc_token_apply_to_lingxi`, `rpc_npc_token_reply_lingxi_apply`。
- `imp_p8_social`（59）：`jieyi_create_team`, `jieyi_demise_leader`, `jieyi_fetch_accelerate_task`, `jieyi_get_letter`, `jieyi_get_seed`, `jieyi_get_tree`, `jieyi_invite`, `jieyi_invite_vote_reply`, `jieyi_kick_player`, `jieyi_modify_team_name`, `jieyi_quit`, `jieyi_recruit_apply`, `jieyi_recruit_create`, `jieyi_recruit_find`, `jieyi_recruit_get_self`, `jieyi_recruit_new_delete`, `jieyi_recruit_new_delete_person`, `jieyi_recruit_new_delete_team`, `jieyi_recruit_new_get_info`, `jieyi_recruit_new_get_self_person_info`, `jieyi_recruit_new_get_self_team_info`, `jieyi_recruit_new_invite_person`, `jieyi_recruit_new_publish`, `jieyi_recruit_new_request_team`, `jieyi_request_season_reward`, `jieyi_reset_skill`, `jieyi_set_skill`, `jieyi_vote_reply`, `jieyi_watering`, `master_post_recruitment`, `master_recruit_personal_student`, `master_recruit_student`, `master_tackle_application`, `master_tackle_personal_application`, `mentor_abort_delete_relation_request`, `mentor_begin_out_of_mentor`, `mentor_clear_request`, `mentor_confirm_chuangong`, `mentor_confirm_chuangong_by_master`, `mentor_confirm_delete_relation_request`, `mentor_equip_chuangong_effect`, `mentor_pull_application`, `mentor_request_delete_relation`, `mentor_stop_chuangong`, `mentor_try_request_chuangong`, `mentor_try_request_chuangong_by_student`, `mentor_unlock_chuangong_effect`, `pull_jieyi_data`, `refresh_mentor_task`, `rpc_get_jieyi_team_mount`, `rpc_mentor_real_recruit_personal_student`, `rpc_mentor_skill_load`, `rpc_mentor_skill_unload`, `rpc_mentor_skill_use`, `student_apply_master`, `student_apply_personal_master`, `student_post_application`, `student_tackle_personal_recruitment`, `student_tackle_recruitment`。
- `imp_p8_xingzhen`（26）：`renwuzhi_task_continue`, `renwuzhi_task_get_stage_reward`, `renwuzhi_task_start`, `rpc_renwuzhi_card_enhance`, `rpc_renwuzhi_card_inherit`, `rpc_renwuzhi_card_plan_save`, `rpc_renwuzhi_card_plan_switch`, `rpc_renwuzhi_card_rankup`, `rpc_renwuzhi_card_refine`, `rpc_renwuzhi_card_refine_confirm`, `rpc_renwuzhi_card_resolve`, `rpc_renwuzhi_draw_100_times`, `rpc_renwuzhi_draw_buy_stuff`, `rpc_renwuzhi_draw_exchange_stuff`, `rpc_renwuzhi_draw_once`, `rpc_renwuzhi_draw_receive_fanli_reward`, `rpc_renwuzhi_draw_receive_monthly_baodi_reward`, `rpc_renwuzhi_draw_receive_rarity_extra_reward`, `rpc_renwuzhi_draw_receive_theme_collection_reward`, `rpc_renwuzhi_draw_receive_total_times_reward`, `rpc_renwuzhi_draw_receive_total_times_reward_new`, `rpc_renwuzhi_draw_ten_times`, `rpc_renwuzhi_poker_exchange_token`, `rpc_renwuzhi_poker_update_signature`, `rpc_ziwei_doushu_break`, `rpc_ziwei_doushu_upgrade`。
- `imp_p8f_r3`（1）：`rpc_diamond_new_prop_unlock`。
- `imp_equip_guild_r2`（1）：`equip_rebuild_confirm`。
## 接线、修复与客户端依据
五组 sync 根并入 CATALOG 和可选根白名单，注册 PERMISSIONS_GROUPS；按各 sync 文件引用的 TW property_schema 逐项校验新增根及声明的客户端可见直接字段 flags。补齐星阵 equip_plans/current_plan、mentor/mentor_skill_data/jieyi_data 根及 jid 的 SOUL_NEED。
登录加载后 restore_p8 补齐默认值，保留 R2 touxiang 解锁、书籍和每日礼数据；合并 activity_info.yayun_reback_info 与 base.festival_coins。独立 SQLite 用例验证旧档、新号、持久进度、瞬态清理和旁观隔离；背包清理按 Schema 区分元数据与物品，师徒/新属性空包保持无写入成功响应。
命格依据真实 buff 和 player 公式，将 QP_RECOVERY_RATE、SPD_RIDE_FAST_RATE 百分比换算到 BUFF_* 输入，空数据数值完全一致。紫微/人物志已审查，但尚无可靠公式叶映射，保留加成接口未接入；不猜测数值。
R3：新属性解锁按 new_attr_unlock[1]/sys_emails[128] 发幂等邮件，邮件落库后才写解锁标记，info.sysid=128；失败和断线可重试。装备重铸预览/确认持久化；引导迟到/重复报告无副作用；跨图落点垂直偏移仍受移动预算约束；未知排行榜记录合法名称。
五人本 2040/2041/2050 定向流程、引导启停、团灭重置、重新登录及返回原实例通过本机测试；修正五处跨任务绕锁。旧联机测试改为通过真实事件生成首领，保留隔离、奖励与团灭断言。重登在主地图仅恢复回本入口，回到实例后再发流程快照。
结义审查撤除无依据的零坐标种树、浇水加分和加速任务倍率计分；领取种子、加速任务、季节奖励缺契约时明确拒绝且不写已领标记，真实活动窗口生效。
## SERVER_DRAFT_POLICY 与未验范围
命格灵犀待办、结义队伍/招募板和副本状态驻留进程内；服务重启不恢复这些共享状态。师徒操作主要限在线角色，传功不模拟逐 tick 与死亡判定；隐藏服务端记账字段不冒充客户端声明；星阵方案 last_switch_ts 沿用分支的仅服务端持久化扩展（flag 9，客户端原声明为 1），不属于客户端可见字段逐位一致的结论。
星阵缺少商店、月卡排期和 XY 奖池等锁表；部分 RewardPack 类型尚未实现；人物志 refine_ji 不计入。相关能力不能视为完整发奖或养成闭环。
副本 gameplay 41/42 检测自动推进、2040 孤立事件桥接、未知事件/空 WAIT_KILL 降级、初始怪物预载、2050 无导航点时回退机关/活怪位置均为明确草稿策略；不能用自动化通关代替真实客户端机制验收。
## 全量验证与下一步
补充锁表检查通过；最终 `run_e2e.py --all` 共 1776 项通过（单元 1429、集成 95、端到端及模拟客户端自检 252），失败 0、错误 0，耗时 685.197 秒。独立单元/集成已执行，空包修复另经 8 项定向测试及最终完整复验。看板工具另有 17 项通过；日志解析支持完整的既有 Buff 提示，并继续拒绝失败或不完整记录。日志位于 验收目录。下一次真机重点：旧角色与新号面板、头像框/星阵余额、解锁邮件领取与重试、重铸确认、三本自然入场/机关/首领/团灭/掉线返回/结算，以及多角色师徒结义。
