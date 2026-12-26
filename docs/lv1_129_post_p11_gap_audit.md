# 台服 63.1.1.79　P11 后的 1–129 级核心缺口

**只读审计，server-only draft。** 以合并并完成统一接线后的 1,554 个唯一表名和 940 条 live C2S 为基线。与[联合审查](wave_p9_p10_p11_review.md)同次提交，未改归档、导出索引、锁表或业务代码。

按下列范围和证据规则，检出 **614 张未锁表**（二进制 593 张，脚本 21 张）和 **623 条未注册 C2S**。表按完整逻辑名去重，方法按大小写敏感的名称去重。这里衡量客户端静态引用与服务端登记之间的差异。静态引用不能证明每个入口都可由普通玩家抵达，也不能证明一定需要在服务端复制整张表。已有路由内部的空处理、拒绝和子流程未实现，须另用实机日志判定。

建议下一轮先复核 A 类 **56 张表、107 条请求**，围绕开销、物品、结算、同队同步和任务阻断逐条核查。B 类有 558 张表、516 条请求，已有客户端证据，需按入口复现后再决定是否补齐。两类均计入以上静态差集。停工入口另列，未混入总数。

## 一、复核顺序与模块计数

1. **先查已接线的扣费路径。** `life_suit_unlock_cost` 在 `hexm/client/gui/controller/bag_new/life_equip_panel.pyc:260` 读取。归档第 1 格无费用字段，第 2–6 格的费用依次为 100,000、150,000、250,000、400,000、500,000。`rpc_life_equips_open_suit_fangan` 已注册，[服务端](../src/hjyy/services/life_skills.py#L534)缺表时按 0 取值。此处计一张表，未重复算作缺失请求。建议优先核对实际扣款、余额不足回滚和重登。

2. **任务与奖励。** `rewards_switch` 有 379 行，`rewards_switch_index` 为一张脚本索引表。`hexm/common/datam_misc.pyc:371,392` 有读取路径。焚玺的 47 条任务引用的 350112 在 `rewards`、`rewards_switch`、`rewards_old` 未找到相同主键，不能假定补表就能补齐该奖励。`equip_suit_table` 虽有客户端和[服务端读点](../src/hjyy/services/tasks.py#L148)，本版任务没有非空 `task_fashion`，因此不列 A 类。核查任务传送、任务导航和重登顺序。

3. **神机万象、交易与副本。** `shenbing_sale_setting` 的 `level_condition` 为 109。把神兵商店关注、求购和银两兑换与个人物品仓库分开复测。正式副本优先核查救援、完成界面、助战、掷点和拍卖，已有 15 个正式场景在规划后缀内未检出新增缺表。

4. **多人同步。** 逐项核对首领伤害统计、队伍位置、战场挂机判定、据点、帮战指挥、帮派仓库和费用。`match_param_multi` 实含 124 生死剑冢和 272 逐鹿雁门关，`wanfa_events` 与 `wanfa_common_events` 也引用 272。共用配置仅对有效低阶行判定。客户端命中或完成通知不能直接决定奖励。

| 模块 | 未锁表 | 未注册 C2S | 其中 A 表 | 其中 A 请求 |
|---|---|---|---|---|
| 任务、剧情与探索 | 27 | 20 | 4 | 3 |
| 大江湖与人物 | 46 | 31 | 2 | 2 |
| 等级、属性与战斗技能 | 27 | 8 | 3 | 0 |
| 秘籍与武学 | 16 | 17 | 1 | 1 |
| 转门派与兵器库 | 8 | 3 | 8 | 3 |
| 宗门与弟子 | 29 | 28 | 0 | 0 |
| 装备、宝石与方案 | 14 | 24 | 2 | 1 |
| 人物志、星阵与收藏 | 26 | 18 | 0 | 0 |
| 神兵、龙栖石与商店 | 10 | 6 | 3 | 6 |
| 战斗、伤害与首领 | 12 | 27 | 3 | 10 |
| 正式副本与结算 | 12 | 18 | 4 | 12 |
| 队伍与匹配 | 5 | 13 | 0 | 4 |
| 论剑、战场与剑冢 | 20 | 49 | 3 | 20 |
| 帮派与势力 | 52 | 102 | 7 | 25 |
| 社交、师徒与门派日常 | 17 | 36 | 0 | 1 |
| 日常、活跃与奖励 | 18 | 20 | 2 | 0 |
| 背包、合成与交易 | 51 | 49 | 4 | 13 |
| 行当、行商与生活 | 33 | 40 | 1 | 0 |
| 场景、移动与交互 | 25 | 75 | 0 | 3 |
| 外观与角色资料 | 19 | 32 | 0 | 0 |
| 主线场景 | 112 | 0 | 5 | 0 |
| 七星秘宝场景 | 1 | 0 | 1 | 0 |
| 帮派试炼场景 | 1 | 0 | 1 | 0 |
| 战场与剑冢场景 | 2 | 0 | 2 | 0 |
| 训练木桩场景 | 31 | 0 | 0 | 0 |
| 七星秘宝 | 0 | 3 | 0 | 3 |
| 角色选择与离线入口 | 0 | 4 | 0 | 0 |
| **合计** | 614 | 623 | 56 | 107 |

## 二、扫描边界和核对方法

全量自动化 2,226 项通过后，以只读方式打开提供的台服归档。扫描进程限制写入本机检查目录，禁止写回索引、加载游戏逻辑或发起网络连接。解码前核对 `resources.tar` 大小、修改时间与索引缓存。相对工具与输入路径均从 `../hjyy-server-research/` 起算。

- `tools/tw_archive.py` 的 `TWArchive.iter_all_raw_ordered` 与 `decode_pyc_bytes` 遍历全部 62,405 个归档模块。逐个对齐索引键、源文件名、存放位置和原始长度。`tools/pyc_tool.py` 递归解析 360,115 个代码对象、84,213,805 条指令及行号表，未发现漏扫模块、解码错误或反汇编错误。
- `tools/export_tw_tables.py` 从 `HD/bin_table/MANIFEST` 核对全部 10,982 张二进制表的来源、键型、行数及列数，差异 0。顶层索引另有 413 张脚本表。对模块目录中的 34,635 个无同名二进制表的数据模块尝试静态求值，得到 34,630 份静态结果，其中 30,372 份为空。脚本结果包含目录内辅助数据，未全部计作业务表。二进制表与 37,735 份场景脚本按逻辑名去重。已锁 1,512 张二进制表和 42 张脚本表，含顶层索引之外 3 张历史空场景表。
- 全量指令中匹配到 4,230 个有直接读点、导入或加载器参数的表名。比对实际 `ExportRows(extra=SUPPLEMENTS, m2=True)` 的键，逐项检查使用模块、调用语境、等级与场景，保留 455 张非场景表。另由映射核验 12 张，由场景模板核验 147 张。对清单中的二进制表再读实际行、比对表头与记录数，脚本表按实际键逐个统计。
- `tools/export_tw_rpc_catalog.py` 对代码对象进行符号栈解析。找到 6,609 个 C2S 记录、4,739 个名称和 2,168 个 S2C 声明。`call_server` 6,265 处，`server.attr` 269 处，帮派前缀转发 70 处，客户端互转相关 4 条，`getattr(server)` 1 处。逐名比较 `rpc_catalog_full.json` 的 C2S 调用数，增加 0、缺少 0。

### 范围与去重

以现有 1–129 级核心玩法、通用功能和指定的 P9–P11 目标为范围，按实际读取或调用的所有者复查。只出现字面量、调试工具、编辑器、第三方库、纯界面布局、镜头、音效或渲染的项均排除。客户端界面实际读取的价格、属性、条件和领取规则仍保留。对 4,785 张非场景二进制表另检索显式等级字段，91 张有可统计数值。开放规则按角色门槛判断，物品品级和技能等级没有充当角色等级。

剔除宠物、乐坊、天慕雅苑、宅邸家园、演艺和装修，Tab6 的 236、237、238、239、260、307、354、374，规划停工的 Tab1、Tab5 休闲活动以及节日引擎和限时联动。`game_play_score_reward` 只有 96、97、154。`screenshot_service.pyc:894–895` 的 `rpc_task_activity_take_photo` 由节日回调发送，`equip_service.pyc:1013` 的 `rpc_task_activity_try_cloth_on` 受 `festival_sale.check_tasks_time` 控制，二者均排除。常规拍照 `finish_task_task_photo` 已注册。

排除 130 级及以上专属系统、转生、200 级面对面交易以及 14 个修习一场景（2146–2156、2159、2160、2193）。例如 `gameplay_opening_rule` 的 66、137、118、155 和 68、105、111、148，`equip_mold_constant[1].level` 为 160，`world_events` 七行 `enroll_require_para` 均为 160。保留低阶实际可用的共表，例如 `memory_wuxue_upgrade` 的 69–129 级行，未将其 149 级行算作新缺口。

### 场景和间接引用

从 `tasks` 的任务类型 1、2，章号 0–13、57–59，按路线图的 28 个场景字段递归取整数并与 `scene_info` 交叉检查，得到 75 个主线场景。另取 15 个正式副本、25 个大小秘境、帮派试炼及门客、帮派宣战、夺宝、金陵平盗、战场、剑冢、七星秘宝和训练场，合计 138 个唯一场景。逐场景比对 `bossArea`、`dialog`、`dynamic_airwall`、`event`、`interactPointStuff`、`monster`、`navipoint`、`npc`、`quest`、`region`、`save_point`、`transportation_npc`、`trap`。P9 指定九章的 28 个场景、正式副本及两种秘境在该范围没有新增差集。`trial_space` 没有 9011，不能按区间补出一项。纯导航网格 `nav_data`、鱼点、产业和游历未扩入。

<details>
<summary>可复算的场景集合和真实加载器</summary>

主线 `5,7,8,10,11,12,13,17,21,28,30,37,43,47,74,2731,4902,4903,6000,6001,15200,15201,15203,15204,15205,15206,15207,15208,15209,15210,15211,15212,15213,15214,15215,15216,15218,15219,15228,19286,19287,19291,19326,21000,21001,21003,21005,21007,21008,21009,21010,21011,21012,21013,21014,21015,21036,21037,21059,21076,22004,22005,22006,22007,22010,22011,22017,80227,250002,260001,260002,260003,260005,260006,260007`。

其他玩法 `5,9,21,28,35,810,811,812,813,814,815,816,817,818,819,1035,1070,2040,2041,2042,2044,2050,2060,2070,2071,2081,2082,2083,2084,2085,2090,2091,2092,2126,2127,4001,4006,4007,9000,9001,9002,9003,9004,9005,9006,9007,9008,9009,9010,9012,9013,9020,9021,9022,9023,9024,9025,9026,9027,9028,9029,9030,10004,11000,24001,902024`。

- `spaces.s{}.bossArea`　`hexm/client/entity_new/component/wanfa/modules/wanfa_util.pyc:22`　`_airwall_get_points`
- `spaces.s%d.event`　`hexm/common/space_common.pyc:1095`　`get_space_event_d`
- `spaces.s%d.interactPointStuff`　`hexm/client/service/interact_com/interact_com_service.pyc:2104`　`check_link_monster`
- `spaces.s%d.monster`　`hexm/common/space_common.pyc:1102`　`get_space_monster_d`
- `spaces.s%d.navipoint`　`hexm/client/net/entities/avatar_members/imp_navigate.pyc:99`　`navigate_get_nearest_pos`
- `spaces.s%d.npc`　`hexm/common/space_common.pyc:1109`　`get_space_npc_d`
- `spaces.s%d.quest`　`hexm/common/space_common.pyc:1116`　`get_space_quest_d`
- `spaces.s{}.region`　`hexm/client/manager/safe_area_manager.pyc:120`　`get_guard_npc_name`
- `spaces.s%d.transportation_npc`　`hexm/client/world/worldm.pyc:1480`　`init_transportation_npc`
- `spaces.s%d.trap`　`hexm/common/space_common.pyc:1144`　`get_space_trap_d`

</details>

行当的 8 张属性表来自 `identity_property_new.pyc` 字段 `table` 与 55、92、200 行的 `datam.get`。4 张培养表来自 `identity_main_new.pyc:35–38` 的 `IDENTITY_TABLE` 和 `identity_produce_new.pyc:230`，另由 `identity_service.pyc:564,585` 复核。其余同名字符串未直接算作表。

目录中 4,739 个名称与角色注册表交集 912 个，11 个由 `rpc_router._INBOUND` 处理，余 3,816 个包含域外内容。角色注册表另有 28 个历史间接名称。先剔除转发给其他客户端的方法、域外及工具接口，再逐项核对调用点，保留 603 个目录内名称。另逐指令复查分支表达式、定时回调、拼接和转发，新增 20 个目录外可还原名称。`rpc_force_wrap_stuffs` 等间接名称已在原 940 条内，均去重。

- `sale_service_base.pyc:93,97,101,110` 用 `MODULE_NAME` 组合求购、撤单、出售、领奖。`market_service.pyc:25` 和 `peddler_service.pyc:19` 给出两个前缀，两个界面的 `qiugou` 调用也已复核。
- `friend_service.pyc:114,207` 只转发两个参数。`sync_server_skill.pyc:21,568–569` 与 `hexm/client/entity_new/component/sync/monster/sync_skill.pyc:12`、`hexm/client/entity_new/component/sync/battle_npc/sync_skill.pyc:9` 交叉确认角色和怪物命中请求使用关键字 `d`。排除宠物。
- `state_pause.pyc` 的两处 `functools.partial` 绑定方法名后没有额外业务参数。其余逐指令项按实际调用指令扣除转发名并分开记录关键字数。

### 复核索引

下列文件来自 `exported_tw_data/`。报告以逻辑字节码路径标识模块。去掉每个 `.pyc` 文件名的最后一个 `c` 即为 `tw_module_index.path_to_key` 内的源路径，再查相应归档键。行号来自代码对象行号表。

| 输入或集合 | SHA-256 |
|---|---|
| `tw_module_index.json` | `16555d3ba20c30f7ee6005427c8bf9ffb1db64cb4e7214e0fcc2f089f42fcc86` |
| `rpc_catalog_full.json` | `9358b7c8537e2e320239024273868276e24e7e7fb51bd5e2ca6ab476d58866c2` |
| `tables_index.json` | `0bbe1a73c163b3f58cc00056df05baeecca2679e74be8c90f8a69c2b21680932` |
| 锁表名 | `06355daf7cea50c101ee6f0436814c2add7ad8c121153b084f13046cf896c7a7` |
| live 路由名 | `92175b323854b5f083886efb5cc2e27b95f145bc6a82a331d0d65926b3ae4f0b` |
| 未锁表名 | `41292dfc08b8fe485b25d67e8132bfe640698311a3b2f60fc536f8be8e6db1a8` |
| 未注册请求名 | `b88a79dbfc826fa9b026cd931ab945f9b337e91af4873b61018b14355322ce59` |

集合指纹按原始名称排序，每行一项，保留末尾换行，以 UTF-8 计算。全量扫描证据保存在本机 `runtime/HJYY-Dev/checks/wave-p9-p11/` 下的 `audit-scan.log`、`audit_meta.json`、`audit_refs.json`、`audit_pyc.json`、`audit_patterns.json`、`audit_calls.json`、`audit_literal_servers.json`、`audit_derived_methods.json`、`routes.json`。这批中间数据没有提交或发布。

## 三、未锁表逐表清单

标记 A、B 对应第一节的复核顺序。按业务模块折叠，同名表只列一次。普通表列出范围内找到的读取位置，同一模块的行号合并。映射表先列定义后列实际使用，场景表列出模板加载点，场景编号来自第二节的配置集合。

<details>
<summary>任务、剧情与探索（27）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `finish_task_emotion` | `bin_table` | `int` | 6 | 直接 | `hexm/common/misc.pyc:1408` |
| A | `main_task_chains` | `pyc_only` | `int` | 10 | 直接 | `hexm/client/manager/task_manager.pyc:1350`<br>`hexm/client/service/collect_story/collect_story_service.pyc:6`<br>`hexm/client/gui/controller/task_end/task_end_panel.pyc:153` |
| A | `npc_task_blackboard` | `pyc_only` | `int` | 2 | 直接 | `hexm/common/ai_agents/server_npc_agent.pyc:271,274,275` |
| A | `task_hide_server_npc` | `bin_table` | `int` | 46 | 直接 | `hexm/client/manager/task_manager.pyc:414` |
| B | `adventure_dialogs` | `bin_table` | `int` | 261 | 直接 | `hexm/common/misc.pyc:835` |
| B | `adventure_yiwen_index` | `bin_table` | `int` | 3 | 直接 | `hexm/client/manager/adventure_manager.pyc:25` |
| B | `collect_main_task_story_npc_dialogs` | `pyc_only` | `str` | 594 | 直接 | `hexm/client/service/collect_story/collect_story_service.pyc:379` |
| B | `collect_story` | `bin_table` | `int` | 60 | 直接 | `hexm/client/service/collect_story/collect_story_service.pyc:55,135,187,295`<br>`hexm/client/service/tianjimilu/tianjimilu_service.pyc:85,113`<br>`hexm/common/misc.pyc:4274`<br>`hexm/client/gui/controller/task_end/task_end_panel.pyc:160`<br>`hexm/client/gui/controller/tianjige/tianjimilu_main.pyc:2878`<br>`hexm/client/gui/controller/tianjige/zdjs_old_item.pyc:282` |
| B | `evil_task` | `bin_table` | `int` | 5 | 直接 | `hexm/client/gui/controller/prison/prison_evil_task.pyc:40,120` |
| B | `group_to_end_id` | `bin_table` | `int` | 17 | 直接 | `hexm/client/gui/controller/task_end/task_end_panel.pyc:197` |
| B | `guider_activity_task_type` | `bin_table` | `int` | 4 | 直接 | `hexm/client/gui/controller/grow_up/grow_up_jhzl.pyc:431,432` |
| B | `init_guider_task` | `bin_table` | `int` | 2 | 直接 | `hexm/client/manager/guider_manager.pyc:408` |
| B | `npc_chat_dialog` | `bin_table` | `int` | 4061 | 直接 | `hexm/client/service/npc_chat/npc_chat_service.pyc:107,203`<br>`hexm/client/gui/controller/npc2/listview_ui_handler_for_npc_chat.pyc:78`<br>`hexm/client/gui/controller/npc2/npc_dialog_select.pyc:55,122`<br>`hexm/client/gui/controller/npc2/npc_panel_right.pyc:116,210,214,217,233,302,390` |
| B | `npc_plot_collection` | `bin_table` | `int` | 36 | 直接 | `hexm/client/service/npc_collection/npc_collection_service.pyc:256`<br>`hexm/client/gui/controller/npc_lover/npc_collection_plot.pyc:118,128,207,238,287,366,375`<br>`hexm/client/gui/controller/npc_lover/npc_collection_story.pyc:86`<br>`hexm/client/gui/controller/npc_lover/npc_lover_date.pyc:366`<br>`hexm/client/gui/controller/npc_lover/npc_lover_util.pyc:424,479,500,501,555` |
| B | `npc_to_story_collection` | `bin_table` | `int` | 7 | 直接 | `hexm/client/gui/controller/npc_lover/npc_collection_plot.pyc:114`<br>`hexm/client/gui/controller/npc_lover/npc_lover_util.pyc:421,474` |
| B | `qiyu_miehuo_config` | `bin_table` | `int` | 4 | 直接 | `hexm/client/service/qiyu_miehuo/qiyu_miehuo_service.pyc:32,62,71` |
| B | `quest_data` | `bin_table` | `str` | 1978 | 直接 | `hexm/client/service/channel_quest/channel_quest_service.pyc:188`<br>`hexm/client/service/guild/guild_crowd_handler.pyc:247`<br>`hexm/client/service/keju/keju_renshi_handler.pyc:89,93`<br>`hexm/client/service/keju/keju_tianshi_handler.pyc:289,322,337,368,387,390,392`<br>`hexm/client/service/youxue/youxue_service.pyc:139,140`<br>`hexm/common/property_define/avatar/youxue.pyc:101`<br>`hexm/common/util/answers.pyc:18,26,45,53`<br>`hexm/client/gui/controller/guild/guild_crowd_panel.pyc:227`<br>`hexm/client/gui/controller/keju/dishi_panel_new.pyc:121,126`<br>`hexm/client/gui/controller/mentor_new/component/mentor_answer_paper_item.pyc:127`<br>`hexm/client/gui/controller/task_answer/normal_answer_panel.pyc:214`<br>`hexm/client/gui/controller/task_answer/normal_answer_panel_new.pyc:286` |
| B | `sneak_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity_new/component/state/state_stun.pyc:41,47,69`<br>`hexm/client/service/sneak/sneak_service.pyc:125,167,194,195` |
| B | `sneak_enemies` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/sneak/sneak_service.pyc:192` |
| B | `story_collect` | `bin_table` | `int` | 16 | 直接 | `hexm/client/gui/controller/collect_hero/collect_hero_main.pyc:95,106,107`<br>`hexm/client/gui/controller/collect_hero/collect_hero_story.pyc:94,157,188`<br>`hexm/client/gui/controller/tianjige/tianjimilu_boss_item.pyc:61` |
| B | `task_order` | `bin_table` | `int` | 10 | 直接 | `hexm/common/misc.pyc:1162,1182,1309,1330,1336,1342,1348,1358` |
| B | `task_retrospection` | `bin_table` | `int` | 59 | 直接 | `hexm/common/property_define/avatar/tasks.pyc:202`<br>`hexm/client/gui/controller/resource_manager/resource_manager_world_cutscene.pyc:122`<br>`hexm/client/gui/controller/task_retrospection/select_task_chapter_page.pyc:45,50,53,167,198,199,252,282`<br>`hexm/client/gui/controller/task_retrospection/task_retrospection_util.pyc:12,13,23,33,49` |
| B | `tasks_npc_come` | `bin_table` | `int` | 61 | 直接 | `hexm/client/entity_new/npc/local_npc.pyc:81` |
| B | `world_common_dialog_options` | `bin_table` | `int` | 90 | 直接 | `hexm/client/service/world_common/world_common_service.pyc:361`<br>`hexm/client/gui/controller/npc/npc_send_gift.pyc:682,696,802` |
| B | `world_common_dialog_weight` | `bin_table` | `int` | 6 | 直接 | `hexm/client/service/world_common/world_common_service.pyc:703` |
| B | `world_track_tasks` | `bin_table` | `int` | 28 | 直接 | `hexm/client/manager/world_track_task_manager.pyc:24` |
| B | `zhuxian_jieyu` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/zhuxian_jieyu/zhuxian_jieyu_service.pyc:39,40,97,104,106,108,150,195,206,207,217,230,231,232,236,240`<br>`hexm/common/space_common.pyc:1537,1541`<br>`hexm/client/gui/controller/mini_task_panel/ui_handler/desc_handler/rescue_key.pyc:75`<br>`hexm/client/gui/handler/rescue_handler.pyc:45` |

</details>

<details>
<summary>大江湖与人物（46）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `bigjianghu_trigger_invert` | `bin_table` | `str` | 789 | 直接 | `hexm/client/service/world_common/world_common_service.pyc:238,751` |
| A | `world_common_new_status_state` | `pyc_only` | `str` | 1 | 直接 | `hexm/client/service/world_common/world_common_service.pyc:20` |
| B | `com_initiative` | `bin_table` | `int` | 1092 | 直接 | `hexm/client/entity/interact_com/component/npc/interact_com_npc.pyc:76`<br>`hexm/client/entity/interact_com/interact_com_entity.pyc:1583`<br>`hexm/client/entity_new/component/anim/anim_states/anim_state_player.pyc:827`<br>`hexm/client/entity_new/component/interactcom/interact_stall.pyc:155`<br>`hexm/client/entity_new/component/interactcom/interactcom.pyc:253`<br>`hexm/client/entity_new/component/state/state_com_interact.pyc:38`<br>`hexm/client/entity_new/component/state/state_com_queue.pyc:43,90`<br>`hexm/client/entity_new/component/state/state_multiple_player_interact.pyc:55`<br>`hexm/client/entity_new/component/state/state_sit_down.pyc:559,592`<br>`hexm/client/entity_new/component/sync/sync_other_player.pyc:103`<br>`hexm/client/entity_new/component/wanfa/modules/lrmc_dingzhuang.pyc:56`<br>`hexm/client/manager/entity_distance_detection/interact_com_distance_manager.pyc:412`<br>`hexm/client/service/interact_com/interact_com_service.pyc:1693,1742,1757,1890,1915,2163,2192`<br>`hexm/client/service/temple_fair/handlers/temple_fair_occupy_seat_handler.pyc:64`<br>`hexm/client/service/tower_defense/tower_defense_service.pyc:103`<br>`hexm/common/consts/action_state_const.pyc:115`<br>`hexm/client/gui/controller/interaction/handler/interact_handler.pyc:149,150,158,247,453,486,501,512,526,581,642,789,810,871`<br>`hexm/client/gui/controller/interaction/handler/thief_handler.pyc:57,58`<br>`hexm/client/gui/controller/interaction/interact_change_name.pyc:60`<br>`hexm/client/gui/controller/interaction/interact_com.pyc:1831,2421,2434,2448,2466,2585,2592,3081,3126,3326,3411,3466,3501,3625,3628,3630,3634`<br>`hexm/client/gui/controller/interaction/interact_snowman.pyc:119,190,334,357,417,432,578,653`<br>`hexm/client/gui/controller/team/team_confirm.pyc:3412`<br>`hexm/client/gui/controller/temple_fair/temple_fair_occupy_seat.pyc:126` |
| B | `com_interact_npc` | `bin_table` | `int` | 114 | 直接 | `hexm/client/entity/interact_com/component/npc/interact_com_npc.pyc:61,145`<br>`hexm/client/entity_new/component/anim/anim_states/anim_state_npc.pyc:141` |
| B | `haoxia_npc_interact` | `bin_table` | `int` | 2 | 直接 | `hexm/client/manager/npc_distance_detection/npc_normal_interaction_helper.pyc:430`<br>`hexm/client/service/yishi/yishi_service.pyc:149,175` |
| B | `mood_state` | `bin_table` | `int` | 8 | 直接 | `hexm/client/entity/component/billboard/battle_npc.pyc:202`<br>`hexm/client/entity_new/component/billboard/battle_npc.pyc:433` |
| B | `npc_alarm_clock` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/npc_alarm_clock/npc_alarm_clock_service.pyc:291,321`<br>`hexm/common/property_define/avatar/npc_alarm_clock.pyc:120,126` |
| B | `npc_chat_collection` | `bin_table` | `int` | 168 | 直接 | `hexm/client/gui/controller/npc2/npc_recent_item.pyc:88`<br>`hexm/client/gui/controller/npc_lover/npc_collection_chat.pyc:74,84,115,138`<br>`hexm/client/gui/controller/npc_lover/npc_lover_util.pyc:605` |
| B | `npc_chat_topic` | `bin_table` | `int` | 168 | 直接 | `hexm/client/service/npc_chat/npc_chat_service.pyc:94,125,169,182,202`<br>`hexm/client/gui/controller/npc2/npc_dialog_select.pyc:124`<br>`hexm/client/gui/controller/npc2/npc_list_contact.pyc:118`<br>`hexm/client/gui/controller/npc2/npc_list_recent.pyc:150,258`<br>`hexm/client/gui/controller/npc2/npc_panel_right.pyc:231,310`<br>`hexm/client/gui/controller/npc2/npc_recent_item.pyc:97,140`<br>`hexm/client/gui/controller/npc_lover/npc_collection_chat.pyc:118`<br>`hexm/client/gui/controller/npc_lover/npc_lover_util.pyc:289` |
| B | `npc_chat_topic_level_trigger` | `bin_table` | `str` | 21 | 直接 | `hexm/client/gui/controller/npc_lover/npc_lover_util.pyc:234` |
| B | `npc_chat_topic_token_trigger` | `bin_table` | `str` | 147 | 直接 | `hexm/client/gui/controller/npc_lover/npc_lover_util.pyc:201` |
| B | `npc_cloth` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/clothes3/base_content_handler.pyc:200`<br>`hexm/client/gui/controller/clothes3/cloth_content.pyc:579,1135`<br>`hexm/client/gui/controller/clothes3/cloth_util.pyc:244,258`<br>`hexm/client/gui/controller/clothes3/view_content_handler.pyc:867`<br>`hexm/client/gui/controller/clothes3/zhuangrong_content_handler.pyc:179` |
| B | `npc_cloth_view` | `bin_table` | `int` | 21 | 直接 | `hexm/client/entity/component/view/view.pyc:434`<br>`hexm/client/entity_new/component/view/view.pyc:387`<br>`hexm/client/entity_new/component/view/view_function_handler/equip_function_handler.pyc:398,415`<br>`hexm/common/property_define/avatar/equip_views.pyc:51`<br>`hexm/client/gui/controller/clothes3/base_content_handler.pyc:291,329`<br>`hexm/client/gui/controller/clothes3/cloth_color.pyc:1454`<br>`hexm/client/gui/controller/clothes3/cloth_util.pyc:164,180,230,261,290,296`<br>`hexm/client/gui/controller/clothes3/fashion_content_handler.pyc:205`<br>`hexm/client/gui/controller/clothes3/view_content_handler.pyc:821,822`<br>`hexm/client/gui/controller/clothes3/zhuangrong_content_handler.pyc:230,264` |
| B | `npc_collision_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/manager/npc_distance_detection/npc_collide_speak_helper.pyc:96`<br>`hexm/client/manager/npc_distance_detection/npc_look_speak_helper.pyc:118`<br>`hexm/client/manager/npc_distance_detection/npc_ride_speak_helper.pyc:98`<br>`hexm/client/manager/npc_speak.pyc:99` |
| B | `npc_collision_library` | `bin_table` | `int` | 13 | 直接 | `hexm/client/manager/npc_distance_detection/npc_collide_speak_helper.pyc:192`<br>`hexm/client/manager/npc_distance_detection/npc_look_speak_helper.pyc:194`<br>`hexm/client/manager/npc_distance_detection/npc_ride_speak_helper.pyc:174` |
| B | `npc_expression_collection` | `bin_table` | `int` | 35 | 直接 | `hexm/client/service/npc_action/npc_action_service.pyc:240`<br>`hexm/client/service/npc_collection/npc_collection_service.pyc:124`<br>`hexm/client/gui/controller/npc_lover/npc_collection_actions.pyc:82,152,171`<br>`hexm/client/gui/controller/npc_lover/npc_lover_dialog.pyc:564,580` |
| B | `npc_follow_config` | `bin_table` | `int` | 104 | 直接 | `hexm/client/manager/npc_distance_detection/npc_normal_interaction_helper.pyc:23`<br>`hexm/common/property_define/avatar/npc_favor.pyc:280`<br>`hexm/client/gui/controller/interaction/interact_com.pyc:1932,3757,3830,3951` |
| B | `npc_move_info` | `bin_table` | `int` | 146 | 直接 | `hexm/client/manager/local_npc_move_manager.pyc:84,108`<br>`hexm/client/service/bot/task_states/state_follow_npc.pyc:96` |
| B | `npc_pattern2no` | `bin_table` | `int` | 1472 | 直接 | `hexm/client/service/bot/task_states/state_base.pyc:269`<br>`hexm/client/service/npc_lover/npc_lover_service.pyc:33`<br>`hexm/common/misc.pyc:2582`<br>`hexm/client/gui/controller/common/task_dialog.pyc:1334`<br>`hexm/client/gui/controller/southsea_detective/southsea_detective_talk_dialog.pyc:428` |
| B | `npc_picture_collection` | `bin_table` | `int` | 22 | 直接 | `hexm/client/gui/controller/npc_lover/npc_collection_photo.pyc:44,77,168`<br>`hexm/client/gui/controller/npc_lover/npc_lover_photo_popup.pyc:113,128,203,243`<br>`hexm/client/gui/controller/npc_lover/npc_lover_util.pyc:282` |
| B | `npc_qingyi_config` | `bin_table` | `int` | 1 | 直接 | `hexm/common/property_define/avatar/npc_favor.pyc:131` |
| B | `npc_qingyi_level` | `bin_table` | `int` | 12 | 直接 | `hexm/client/service/npc_lover/npc_lover_service.pyc:245,249`<br>`hexm/common/property_define/avatar/npc_favor.pyc:137`<br>`hexm/client/gui/controller/common/common_pop_npc_info.pyc:54`<br>`hexm/client/gui/controller/npc2/npc_contact_item.pyc:121`<br>`hexm/client/gui/controller/npc_lover/npc_jieyuan_panel.pyc:176,179,185`<br>`hexm/client/gui/controller/npc_lover/npc_lover_dialog.pyc:212`<br>`hexm/client/gui/controller/npc_lover/npc_lover_enterance_npcs.pyc:131`<br>`hexm/client/gui/controller/npc_lover/npc_lover_level_tip.pyc:75`<br>`hexm/client/gui/controller/npc_lover/npc_lover_main.pyc:450,453,459,599,651` |
| B | `npc_random_pos` | `bin_table` | `int` | 1 | 直接 | `hexm/client/manager/local_npc_manager.pyc:811,820,825,844` |
| B | `npc_recycle_data` | `bin_table` | `int` | 14 | 直接 | `hexm/client/service/npc_recycle/npc_recycle_service.pyc:28,49`<br>`hexm/common/property_define/avatar/npc_recycle.pyc:38` |
| B | `npc_refresh_rule` | `bin_table` | `int` | 10 | 直接 | `hexm/client/entity/interact_com/component/npc/interact_com_npc.pyc:75` |
| B | `npc_to_chat_collection` | `bin_table` | `int` | 7 | 直接 | `hexm/client/gui/controller/npc_lover/npc_collection_chat.pyc:66` |
| B | `npc_to_expression_collection` | `bin_table` | `int` | 7 | 直接 | `hexm/client/gui/controller/npc_lover/npc_collection_actions.pyc:75`<br>`hexm/client/gui/controller/npc_lover/npc_lover_dialog.pyc:470` |
| B | `npc_to_mail_collection` | `bin_table` | `int` | 7 | 直接 | `hexm/client/gui/controller/npc_lover/npc_collection_lover_mails.pyc:85` |
| B | `npc_to_picture_collection` | `bin_table` | `int` | 7 | 直接 | `hexm/client/gui/controller/npc_lover/npc_collection_photo.pyc:148,162` |
| B | `npc_to_voice_collection` | `bin_table` | `int` | 7 | 直接 | `hexm/client/gui/controller/npc_lover/npc_collection_voice.pyc:291`<br>`hexm/client/gui/controller/npc_lover/npc_lover_dialog.pyc:418`<br>`hexm/client/gui/controller/zone/zone_npc_voice_set_popup.pyc:220` |
| B | `npc_to_zone_collection` | `bin_table` | `int` | 7 | 直接 | `hexm/client/gui/controller/npc_lover/npc_collection_kezhan.pyc:84`<br>`hexm/client/gui/controller/npc_lover/npc_lover_util.pyc:459` |
| B | `npc_token` | `bin_table` | `int` | 49 | 直接 | `hexm/client/service/npc_collection/npc_collection_service.pyc:388`<br>`hexm/client/service/npc_lover/npc_lover_service.pyc:87,103,119,146,178,257`<br>`hexm/common/property_define/avatar/npc_token.pyc:22`<br>`hexm/client/gui/controller/bag_new/stuff_func.pyc:1011`<br>`hexm/client/gui/controller/npc_lover/npc_jieyuan_panel.pyc:410,470`<br>`hexm/client/gui/controller/npc_lover/npc_lover_util.pyc:18,48,74,112,145,181,388,681,686,691`<br>`hexm/client/gui/controller/npc_lover/npc_photo_list.pyc:92`<br>`hexm/client/gui/controller/npc_lover/npc_token_upgrade.pyc:266,387,427,612,658,665,748,830,1010` |
| B | `npc_token_level_mode` | `bin_table` | `int` | 59 | 直接 | `hexm/client/service/npc_lover/npc_lover_service.pyc:90`<br>`hexm/client/gui/controller/npc_lover/npc_lover_util.pyc:100`<br>`hexm/client/gui/controller/npc_lover/npc_token_upgrade.pyc:732` |
| B | `npc_token_map` | `bin_table` | `int` | 7 | 直接 | `hexm/client/gui/controller/npc_lover/npc_jieyuan_panel.pyc:280`<br>`hexm/client/gui/controller/npc_lover/npc_token_upgrade.pyc:210` |
| B | `npc_token_star_mode` | `bin_table` | `int` | 5 | 直接 | `hexm/client/service/npc_lover/npc_lover_service.pyc:106`<br>`hexm/client/gui/controller/npc_lover/npc_lover_util.pyc:170`<br>`hexm/client/gui/controller/npc_lover/npc_token_upgrade.pyc:816` |
| B | `npc_token_vistit` | `bin_table` | `int` | 7 | 直接 | `hexm/client/service/npc_lover/npc_lover_service.pyc:440,465`<br>`hexm/client/gui/controller/npc_lover/npc_lover_visit_panel.pyc:72,75,78` |
| B | `npc_total_collection` | `bin_table` | `int` | 7 | 直接 | `hexm/client/service/npc_collection/npc_collection_service.pyc:352`<br>`hexm/client/gui/controller/npc_lover/npc_collection_actions.pyc:53`<br>`hexm/client/gui/controller/npc_lover/npc_collection_chat.pyc:44`<br>`hexm/client/gui/controller/npc_lover/npc_collection_kezhan.pyc:59`<br>`hexm/client/gui/controller/npc_lover/npc_collection_lover_mails.pyc:54`<br>`hexm/client/gui/controller/npc_lover/npc_collection_photo.pyc:141`<br>`hexm/client/gui/controller/npc_lover/npc_collection_plot.pyc:93`<br>`hexm/client/gui/controller/npc_lover/npc_collection_unlock_popup.pyc:124`<br>`hexm/client/gui/controller/npc_lover/npc_collection_voice.pyc:200`<br>`hexm/client/gui/controller/npc_lover/npc_lover_collection_panel.pyc:110,200,236,248`<br>`hexm/client/gui/controller/npc_lover/npc_lover_level_tip.pyc:237`<br>`hexm/client/gui/controller/npc_lover/npc_lover_main.pyc:133,139,145`<br>`hexm/client/gui/controller/npc_lover/npc_lover_util.pyc:738` |
| B | `npcs_fight_special` | `bin_table` | `int` | 105 | 直接 | `hexm/client/manager/npc_distance_detection/npc_normal_interaction_helper.pyc:144` |
| B | `npcs_fliter` | `bin_table` | `int` | 1 | 直接 | `hexm/client/manager/npc_distance_detection/npc_collide_speak_helper.pyc:21`<br>`hexm/client/manager/npc_distance_detection/npc_look_speak_helper.pyc:20`<br>`hexm/client/manager/npc_distance_detection/npc_normal_interaction_helper.pyc:22`<br>`hexm/client/manager/npc_distance_detection/npc_ride_speak_helper.pyc:19`<br>`hexm/client/manager/npc_distance_detection/npc_single_speak_helper.pyc:24`<br>`hexm/client/manager/npc_distance_detection/npc_speak_helper.pyc:20` |
| B | `player_favor` | `bin_table` | `int` | 12 | 直接 | `hexm/client/net/entities/avatar_members/imp_friend.pyc:22`<br>`hexm/client/service/friend/friend_service.pyc:1456,1468,1472`<br>`hexm/client/gui/controller/common/common_pop_player_info.pyc:2045,3230`<br>`hexm/client/gui/controller/email/friend_list_float.pyc:334`<br>`hexm/client/gui/controller/email/send_present_float.pyc:115`<br>`hexm/client/gui/controller/friend2/friend_num_float.pyc:27,58` |
| B | `xiayi_clue` | `bin_table` | `int` | 29 | 直接 | `hexm/client/manager/npc_distance_detection/npc_speak_xiayi_helper.pyc:80`<br>`hexm/client/service/xiayi/xiayi_service.pyc:39`<br>`hexm/common/property_define/avatar/xiayi.pyc:32`<br>`hexm/client/gui/controller/xiayi/clue_item.pyc:50,51`<br>`hexm/client/gui/controller/xiayi/xiayi_clue.pyc:144,187,196`<br>`hexm/client/gui/controller/xiayi/xiayi_float.pyc:60,69` |
| B | `xiayi_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/manager/npc_distance_detection/npc_speak_xiayi_helper.pyc:37,49,81`<br>`hexm/client/manager/npc_talk.pyc:433`<br>`hexm/client/service/xiayi/xiayi_service.pyc:56,76,114,156`<br>`hexm/common/property_define/avatar/haoxia.pyc:134` |
| B | `xiayi_npc` | `bin_table` | `int` | 42 | 直接 | `hexm/client/entity/component/billboard/npc.pyc:267`<br>`hexm/client/entity_new/component/billboard/npc.pyc:541` |
| B | `xiayi_rescue` | `bin_table` | `int` | 14 | 直接 | `hexm/client/gui/controller/rescue/rescue_select.pyc:364` |
| B | `xiayi_value` | `bin_table` | `int` | 7 | 直接 | `hexm/client/service/xiayi/xiayi_service.pyc:104` |
| B | `xingge_npc_event` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/xingge_npc/xingge_npc_service.pyc:28,44,61` |

</details>

<details>
<summary>等级、属性与战斗技能（27）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `player_max_exp` | `bin_table` | `int` | 200 | 直接 | `hexm/client/gui/controller/character_property/character_property_exp_detail.pyc:85` |
| A | `player_pursue_exp_consts` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/character_property/character_property_exp_detail.pyc:71,87,90,91` |
| A | `player_pursue_exp_factor` | `bin_table` | `int` | 3000 | 直接 | `hexm/client/gui/controller/character_property/character_property_exp_detail.pyc:103` |
| B | `acupoints` | `bin_table` | `int` | 40 | 直接 | `hexm/client/service/acupoint/acupoint_service.pyc:83`<br>`hexm/common/property_define/avatar/acupoint.pyc:27,83` |
| B | `anqis` | `bin_table` | `int` | 70 | 直接 | `hexm/client/service/interact_com/anqi_service.pyc:208`<br>`hexm/common/property_define/avatar/anqi.pyc:34`<br>`hexm/client/gui/controller/dungeon/anqi_panel.pyc:281`<br>`hexm/client/gui/controller/dungeon/anqi_panel_pc.pyc:260,363,412,435` |
| B | `character_core_attr2prop` | `pyc_only` | `int+str` | 11 | 直接 | `hexm/client/gui/controller/mingge/character_tip.pyc:190` |
| B | `common_cost_skill` | `bin_table` | `int` | 7 | 直接 | `hexm/client/entity_new/component/skill/skill_use_helper.pyc:420,466`<br>`hexm/common/common_cost_handler.pyc:22`<br>`hexm/client/gui/controller/shujia/dashuizhang_shuiche.pyc:84`<br>`hexm/client/gui/controller/skills/skill_panel_handler_grey.pyc:68`<br>`hexm/client/gui/controller/skills/skill_wanfa_button.pyc:261` |
| B | `fly_skill_anxiang` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity_new/component/skill/combo_flash.pyc:77` |
| B | `grow_data` | `bin_table` | `int` | 200 | 直接 | `hexm/client/service/acupoint/acupoint_service.pyc:87`<br>`hexm/client/service/guild/guild_activity_handler.pyc:275`<br>`hexm/client/service/identity/identity_service.pyc:327`<br>`hexm/client/service/potential/potential_service.pyc:227`<br>`hexm/client/service/skills/skill_service.pyc:271`<br>`hexm/client/service/stuff/stuff_service.pyc:721`<br>`hexm/common/growup_misc.pyc:26,43,67,96,125,157`<br>`hexm/client/gui/controller/grow_up/grow_up_cultivation.pyc:128`<br>`hexm/client/gui/controller/grow_up/grow_up_p1.pyc:83`<br>`hexm/client/gui/controller/grow_up/grow_up_p2.pyc:92` |
| B | `grow_level_data` | `bin_table` | `int` | 4 | 直接 | `hexm/common/growup_misc.pyc:141`<br>`hexm/client/gui/controller/grow_up/grow_up_cultivation.pyc:136`<br>`hexm/client/gui/controller/grow_up/grow_up_item.pyc:168`<br>`hexm/client/gui/controller/grow_up/grow_up_p1.pyc:91`<br>`hexm/client/gui/controller/grow_up/grow_up_p2.pyc:100` |
| B | `grow_param_data` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/acupoint/acupoint_service.pyc:88`<br>`hexm/client/service/guild/guild_activity_handler.pyc:276`<br>`hexm/client/service/identity/identity_service.pyc:328`<br>`hexm/client/service/potential/potential_service.pyc:228`<br>`hexm/client/service/skills/skill_service.pyc:272`<br>`hexm/client/service/stuff/stuff_service.pyc:722`<br>`hexm/common/growup_misc.pyc:27,44,68,97,126,158`<br>`hexm/client/gui/controller/grow_up/grow_up_cultivation.pyc:129`<br>`hexm/client/gui/controller/grow_up/grow_up_p1.pyc:84`<br>`hexm/client/gui/controller/grow_up/grow_up_p2.pyc:93` |
| B | `juexue_params` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity_new/component/skill/skill_helper.pyc:740,741,780,781` |
| B | `passive_719_skill_data` | `bin_table` | `int` | 200 | 直接 | `hexm/client/gui/controller/secret_book/secret_book_detail.pyc:512`<br>`hexm/client/gui/controller/secret_book/secret_book_enhance.pyc:135` |
| B | `passive_skills` | `bin_table` | `str` | 5724 | 直接 | `hexm/client/service/artifact/artifact_forge_service.pyc:897`<br>`hexm/client/service/artifact/longshouyu_service.pyc:229`<br>`hexm/client/service/equip/equip_studio_service.pyc:363,428`<br>`hexm/client/service/jingmai/jingmai_service.pyc:179`<br>`hexm/client/service/secret_book/secret_book_service.pyc:315,356`<br>`hexm/common/datam_misc.pyc:158,161`<br>`hexm/common/growup_misc.pyc:122`<br>`hexm/common/renwuzhi/renwuzhi_card_manager.pyc:292`<br>`hexm/client/gui/controller/bag_new/stuff_equip_info_float.pyc:1584,1740,1908`<br>`hexm/client/gui/controller/equip_artifact/artifact_auction_shop/artifact_search_panel.pyc:318`<br>`hexm/client/gui/controller/equip_artifact/artifact_auction_shop/artifact_skill_filter.pyc:99`<br>`hexm/client/gui/controller/equip_new/equip_diamond_gongming.pyc:145,146`<br>`hexm/client/gui/controller/equip_new/equip_mingzhui.pyc:271,274,504,508,513,600,604,627,631,637`<br>`hexm/client/gui/controller/equip_new/equip_suit_upstep.pyc:197`<br>`hexm/client/gui/controller/equip_workshop/equip_jinglian.pyc:361`<br>`hexm/client/gui/controller/equip_workshop/equip_jinglian_new.pyc:901,946`<br>`hexm/client/gui/controller/faction/faction_collect.pyc:149`<br>`hexm/client/gui/controller/faction/faction_collect_detail.pyc:49,130`<br>`hexm/client/gui/controller/identity_new_life/identity_new_peiyuan_pro_detail.pyc:406,898`<br>`hexm/client/gui/controller/martial_memory/martial_memory_resonate.pyc:450,472,624`<br>`hexm/client/gui/controller/persona/persona_chuzhan.pyc:297,311,316,318,325,327`<br>`hexm/client/gui/controller/persona/persona_link_float.pyc:78,85,90,92`<br>`hexm/client/gui/controller/persona/persona_peizhi.pyc:1227,1241,1246,1248,1254,1256,1265,1267,1290,1291`<br>`hexm/client/gui/controller/persona_play_poker/persona_lianxie_info.pyc:135`<br>`hexm/client/gui/controller/secret_book/secret_book_detail.pyc:509`<br>`hexm/client/gui/controller/secret_book/secret_book_enhance.pyc:132`<br>`hexm/client/gui/controller/secret_book/secret_book_enlightened.pyc:298,722`<br>`hexm/client/gui/controller/zwds/zwds_lvup.pyc:112` |
| B | `school_atk_type` | `bin_table` | `int` | 3 | 直接 | `hexm/common/consts/identity_consts.pyc:57,58` |
| B | `school_juexue` | `bin_table` | `int` | 10 | 直接 | `hexm/client/service/skills/skill_service.pyc:211`<br>`hexm/common/consts/stuff_recycle_consts.pyc:95` |
| B | `school_skill` | `bin_table` | `int` | 20 | 直接 | `hexm/common/property_define/avatar/skills.pyc:76`<br>`hexm/common/property_define/other_avatar/skills.pyc:55`<br>`hexm/client/gui/controller/skill/skill_force/skill_force_select.pyc:22`<br>`hexm/client/gui/controller/skill/skill_move/skill_move_select.pyc:17` |
| B | `skill_cost_stuffs` | `bin_table` | `str` | 170 | 直接 | `hexm/client/entity_new/component/skill/skill_use_helper.pyc:428,430`<br>`hexm/client/service/skills/skill_use_handler.pyc:127,129` |
| B | `skill_intensify_ef_buff` | `pyc_only` | `tuple` | 110 | 直接 | `hexm/common/property_define/avatar/skill_item.pyc:324`<br>`hexm/client/gui/controller/skill/skill_move/skill_move_upgrade.pyc:302` |
| B | `skill_intensify_ef_cost` | `pyc_only` | `tuple` | 100 | 直接 | `hexm/common/property_define/avatar/skill_item.pyc:328`<br>`hexm/client/gui/controller/skill/skill_move/skill_move_upgrade.pyc:304` |
| B | `skill_intensify_ef_damage` | `pyc_only` | `tuple` | 100 | 直接 | `hexm/common/property_define/avatar/skill_item.pyc:320`<br>`hexm/client/gui/controller/skill/skill_move/skill_move_upgrade.pyc:300` |
| B | `skill_intensify_exp` | `pyc_only` | `tuple` | 10 | 直接 | `hexm/common/misc.pyc:250` |
| B | `skill_intensify_level` | `pyc_only` | `tuple` | 10 | 直接 | `hexm/common/misc.pyc:243` |
| B | `skill_intensify_setting` | `bin_table` | `int` | 5 | 直接 | `hexm/client/gui/controller/skill/skill_move/skill_move_upgrade.pyc:145,366`<br>`hexm/client/gui/controller/skill/skill_move/skill_move_upgrade_sand.pyc:432` |
| B | `skill_learn_stuffs` | `pyc_only` | `tuple` | 30 | 直接 | `hexm/client/gui/controller/skill/skill_main.pyc:258` |
| B | `skill_relation` | `bin_table` | `int` | 2790 | 直接 | `hexm/common/property_define/common_prop/skills.pyc:78` |
| B | `skill_study_consume_table` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/skill/skill_create/skill_manufacture/skill_manufacture_learning.pyc:200,597` |

</details>

<details>
<summary>秘籍与武学（16）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `secret_book_refine` | `bin_table` | `int` | 3 | 直接 | `hexm/client/gui/controller/secret_book/secret_book_refine.pyc:146,252,273` |
| B | `bao_xia_bang_kai` | `bin_table` | `int` | 10 | 直接 | `hexm/client/service/stuff/stuff_service.pyc:1671,1673`<br>`hexm/client/gui/controller/bag_new/stuff_func.pyc:3040`<br>`hexm/client/gui/controller/chat/new_talk_popo/popo_component/open_box.pyc:92,94`<br>`hexm/client/gui/controller/common/confirm_dialog2.pyc:838,839` |
| B | `memory_skill_change_plan` | `bin_table` | `int` | 416 | 直接 | `hexm/common/combat/skill_misc_deco.pyc:55,114,188,256,318`<br>`hexm/client/gui/controller/martial_memory/martial_memory_resonate.pyc:446`<br>`hexm/client/gui/controller/martial_memory/martial_memory_train.pyc:384`<br>`hexm/client/gui/controller/martial_memory/martial_skill_upgrade.pyc:180,185` |
| B | `memory_skill_change_plan_index` | `bin_table` | `int` | 416 | 直接 | `hexm/common/combat/skill_misc_deco.pyc:56,115,189,257,319` |
| B | `memory_wuxue_cost` | `bin_table` | `str` | 940 | 直接 | `hexm/client/service/martial_memory/martial_memory_service.pyc:571,959`<br>`hexm/client/gui/controller/martial_memory/martial_memory_train.pyc:225,226,252,253,446,447,543,544` |
| B | `memory_wuxue_hole` | `bin_table` | `str` | 500 | 直接 | `hexm/client/service/martial_memory/martial_memory_service.pyc:532,612,665,934,997,1066`<br>`hexm/common/property_define/avatar/memory_wuxue.pyc:24,38,117,140`<br>`hexm/client/gui/controller/martial_memory/martial_memory_resonate.pyc:436,443,657,712,713`<br>`hexm/client/gui/controller/martial_memory/martial_skill_upgrade.pyc:146` |
| B | `memory_wuxue_hole_max_level` | `bin_table` | `str` | 100 | 直接 | `hexm/client/service/martial_memory/martial_memory_service.pyc:255` |
| B | `memory_wuxue_misc` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/martial_memory/martial_memory_service.pyc:138,898,900`<br>`hexm/common/property_define/avatar/memory_wuxue.pyc:32,39`<br>`hexm/client/gui/controller/martial_memory/martial_memory_main.pyc:476,887`<br>`hexm/client/gui/controller/martial_memory/martial_memory_resonate.pyc:466,555,613,631`<br>`hexm/client/gui/controller/martial_memory/martial_memory_train.pyc:308,614,635,714,751,755` |
| B | `memory_wuxue_prop` | `bin_table` | `str` | 10340 | 直接 | `hexm/client/service/martial_memory/martial_memory_service.pyc:841,856` |
| B | `memory_wuxue_prop_attr_total` | `bin_table` | `str` | 10340 | 直接 | `hexm/client/service/martial_memory/martial_memory_service.pyc:664,822` |
| B | `memory_wuxue_prop_max_step` | `bin_table` | `str` | 220 | 直接 | `hexm/client/service/martial_memory/martial_memory_service.pyc:251` |
| B | `memory_wuxue_prop_v1` | `bin_table` | `str` | 10340 | 直接 | `hexm/common/property_define/avatar/memory_wuxue.pyc:139` |
| B | `memory_wuxue_skill` | `bin_table` | `str` | 200 | 直接 | `hexm/client/service/martial_memory/martial_memory_service.pyc:1061`<br>`hexm/common/property_define/avatar/memory_wuxue.pyc:125`<br>`hexm/client/gui/controller/martial_memory/martial_memory_main.pyc:457`<br>`hexm/client/gui/controller/martial_memory/martial_memory_resonate.pyc:243,541`<br>`hexm/client/gui/controller/martial_memory/martial_memory_train.pyc:380,493,725`<br>`hexm/client/gui/controller/martial_memory/martial_skill_upgrade.pyc:177,181,192` |
| B | `memory_wuxue_upgrade` | `bin_table` | `str` | 100 | 直接 | `hexm/client/service/martial_memory/martial_memory_service.pyc:247,875`<br>`hexm/common/property_define/avatar/memory_wuxue.pyc:108`<br>`hexm/client/gui/controller/martial_memory/martial_memory_common.pyc:17,110`<br>`hexm/client/gui/controller/martial_memory/martial_memory_resonate.pyc:544`<br>`hexm/client/gui/controller/martial_memory/martial_memory_train.pyc:407` |
| B | `secret_book_dunwu` | `bin_table` | `str` | 486 | 直接 | `hexm/client/service/secret_book/secret_book_service.pyc:368`<br>`hexm/common/property_define/avatar/secret_book.pyc:168,175,183,195,309,381`<br>`hexm/client/gui/controller/icon_new/stuff_icon.pyc:1088`<br>`hexm/client/gui/controller/secret_book/secret_book_detail.pyc:161,469,474,571`<br>`hexm/client/gui/controller/secret_book/secret_book_enlightened.pyc:29`<br>`hexm/client/gui/controller/secret_book/secret_book_item.pyc:213` |
| B | `secret_book_dunwu_collection` | `bin_table` | `int` | 10 | 直接 | `hexm/client/service/secret_book/secret_book_service.pyc:302,310,351`<br>`hexm/client/gui/controller/secret_book/secret_book_equip_op.pyc:702` |

</details>

<details>
<summary>转门派与兵器库（8）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `bingqiku_points` | `bin_table` | `int` | 1620 | 直接 | `hexm/common/property_define/avatar/bingqiku.pyc:43` |
| A | `bingqiku_weapons` | `bin_table` | `int` | 150 | 直接 | `hexm/common/property_define/avatar/bingqiku.pyc:108,133,156,170` |
| A | `school_change_diamond` | `bin_table` | `int` | 24 | 直接 | `hexm/client/service/secret_book/secret_book_service.pyc:418,454,470`<br>`hexm/common/equip_attr_manager.pyc:1007`<br>`hexm/client/gui/controller/shop/school_shop/change_school_shop_gem.pyc:180,310,389` |
| A | `school_change_dragon_diamond` | `bin_table` | `int` | 8 | 直接 | `hexm/client/service/artifact/artifact_forge_service.pyc:261,264,306,335`<br>`hexm/common/property_define/avatar/stuffs.pyc:1316` |
| A | `school_change_refine` | `bin_table` | `int` | 3 | 直接 | `hexm/client/service/equip/equip_attr_service.pyc:57,81,82,91,92,120`<br>`hexm/common/equip_attr_manager.pyc:807` |
| A | `school_change_secret` | `bin_table` | `int` | 40 | 直接 | `hexm/client/service/secret_book/secret_book_service.pyc:391`<br>`hexm/client/gui/controller/shop/school_shop/change_school_shop_secret.pyc:50,177` |
| A | `school_change_secret_book` | `bin_table` | `int` | 5 | 直接 | `hexm/client/gui/controller/secret_book/secret_book_change.pyc:255` |
| A | `school_change_secret_type_to_id` | `bin_table` | `str` | 40 | 直接 | `hexm/client/gui/controller/shop/school_shop/change_school_shop_secret.pyc:261,262` |

</details>

<details>
<summary>宗门与弟子（29）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| B | `disciple_battle_config` | `bin_table` | `int` | 8 | 直接 | `hexm/client/gui/controller/zongmen/battle_report/blood_widget.pyc:14,45` |
| B | `disciple_book_exp` | `pyc_only` | `tuple` | 185 | 直接 | `hexm/client/service/zongmen/handlers/zongmen_task_handler.pyc:274,321`<br>`hexm/common/consts/zongmen_book_consts.pyc:40,70`<br>`hexm/common/shangzong_components/imp_shangzong_baoku.pyc:514,527,568,599`<br>`hexm/common/zongmen_components/imp_zongmen_disciple.pyc:361,439,448`<br>`hexm/client/gui/controller/zongmen/battle_report/battle_report_detail.pyc:294`<br>`hexm/client/gui/controller/zongmen/battle_report/battle_report_panel_new.pyc:236`<br>`hexm/client/gui/controller/zongmen/buildings/zongmen_building_secretbook.pyc:491,525,557`<br>`hexm/client/gui/controller/zongmen/buildings/zongmen_building_transform.pyc:394`<br>`hexm/client/gui/controller/zongmen/buildings/zongmen_cg_disciple_select.pyc:57`<br>`hexm/client/gui/controller/zongmen/buildings/zongmen_disciple_book_select_float.pyc:75`<br>`hexm/client/gui/controller/zongmen/buildings/zongmen_gongfa_book_select_float.pyc:80`<br>`hexm/client/gui/controller/zongmen/buildings/zongmen_gongfa_book_shop.pyc:222`<br>`hexm/client/gui/controller/zongmen/buildings/zongmeng_building_gongfa_detail.pyc:392`<br>`hexm/client/gui/controller/zongmen/main/zongmen_peiyang_book_change.pyc:94,98`<br>`hexm/client/gui/controller/zongmen/main/zongmen_peiyang_book_info.pyc:95,102`<br>`hexm/client/gui/controller/zongmen/peiyang/zongmen_peiyang_book_change.pyc:94,98`<br>`hexm/client/gui/controller/zongmen/peiyang/zongmen_peiyang_book_info.pyc:97,104`<br>`hexm/client/gui/controller/zongmen/peiyang/zongmen_peiyang_info.pyc:692` |
| B | `disciple_hitpoints` | `bin_table` | `int` | 1343 | 直接 | `hexm/common/ai_agents/server_disciple_agent.pyc:1208` |
| B | `disciple_jingmai_node_num` | `bin_table` | `int` | 87 | 直接 | `hexm/client/service/zongmen/zongmen_service.pyc:516`<br>`hexm/client/gui/controller/zongmen/peiyang/zongmen_peiyang_jingmai.pyc:720,763` |
| B | `disciple_monster_proto` | `bin_table` | `str` | 540 | 直接 | `hexm/client/gui/controller/zongmen/battle/zongmen_peiyang_npc.pyc:28` |
| B | `disciple_mood2state` | `bin_table` | `int` | 101 | 直接 | `hexm/common/consts/zongmen_building_consts.pyc:126` |
| B | `disciple_mood_state` | `bin_table` | `int` | 8 | 直接 | `hexm/client/entity/component/billboard/local_entity.pyc:76`<br>`hexm/client/service/zongmen/handlers/zongmen_disciple_handler.pyc:20`<br>`hexm/client/gui/controller/zongmen/work/zongmen_work_assgin_main.pyc:160`<br>`hexm/client/gui/controller/zongmen/work/zongmen_work_detail_float.pyc:237` |
| B | `disciple_passive_skills` | `bin_table` | `str` | 601 | 直接 | `hexm/common/property_define/disciple/passive_skills.pyc:30`<br>`hexm/client/gui/controller/faction/faction_kill_tip.pyc:87`<br>`hexm/client/gui/controller/zongmen/battle/battle_simulator_handler.pyc:160`<br>`hexm/client/gui/controller/zongmen/battle/zongmen_peiyang_npc.pyc:269,291` |
| B | `disciple_product_skill` | `bin_table` | `int` | 12 | 直接 | `hexm/common/zongmen_components/imp_zongmen_disciple.pyc:216`<br>`hexm/client/gui/controller/zongmen/main/zongmen_peiyang_info.pyc:807`<br>`hexm/client/gui/controller/zongmen/peiyang/zongmen_peiyang_info.pyc:903`<br>`hexm/client/gui/controller/zongmen/work/zongmen_work_assgin_main.pyc:92` |
| B | `disciple_state` | `bin_table` | `int` | 10 | 直接 | `hexm/client/gui/controller/interaction/interact_com.pyc:1858`<br>`hexm/client/gui/controller/zongmen/buildings/zongmen_cg_disciple_select.pyc:146`<br>`hexm/client/gui/controller/zongmen/buildings/zongmen_training_disciple_select.pyc:95`<br>`hexm/client/gui/controller/zongmen/component/zongmen_card_item.pyc:269,414` |
| B | `disciple_team_state` | `bin_table` | `int` | 14 | 直接 | `hexm/common/consts/zongmen_team_consts.pyc:321`<br>`hexm/common/zongmen_components/imp_zongmen_team.pyc:241,243`<br>`hexm/client/gui/controller/zongmen/battle/zongmen_pata_pve_team.pyc:254,351`<br>`hexm/client/gui/controller/zongmen/main/zongmen_chiyao.pyc:371`<br>`hexm/client/gui/controller/zongmen/main/zongmen_mainpage.pyc:79`<br>`hexm/client/gui/controller/zongmen/main/zongmen_shangzhen.pyc:877,896,1216`<br>`hexm/client/gui/controller/zongmen/map/shangzong_map_choose_team_unit.pyc:110`<br>`hexm/client/gui/controller/zongmen/map/shangzong_map_team_item.pyc:194,204,359` |
| B | `zongmen_fuben_config` | `bin_table` | `int` | 652 | 直接 | `hexm/client/gui/controller/faction/faction_event_main.pyc:666,696`<br>`hexm/client/gui/controller/zongmen/battle/zongmen_fight_float.pyc:22`<br>`hexm/client/gui/controller/zongmen/battle/zongmen_pata_pve_utils.pyc:244`<br>`hexm/client/gui/controller/zongmen/map/shangzong_judian_battle_item.pyc:70`<br>`hexm/client/gui/controller/zongmen/map/shangzong_map_battle_unit.pyc:61` |
| B | `zongmen_map_monster` | `bin_table` | `int` | 10 | 直接 | `hexm/common/zongmen_components/imp_zongmen_random_event.pyc:214`<br>`hexm/client/gui/controller/faction/faction_event_main.pyc:374,659,690` |
| B | `zongmen_map_resource` | `bin_table` | `int` | 40 | 直接 | `hexm/common/zongmen_components/imp_zongmen_random_event.pyc:212`<br>`hexm/client/gui/controller/faction/faction_event_main.pyc:625,712` |
| B | `zongmen_npc_event_config` | `bin_table` | `int` | 7 | 直接 | `hexm/client/gui/controller/faction/faction_event_main.pyc:578,579,819` |
| B | `zongmen_npc_event_state` | `bin_table` | `int` | 2 | 直接 | `hexm/common/zongmen_components/imp_zongmen_npc_event.pyc:76`<br>`hexm/client/gui/controller/zongmen/component/zongmen_buff_detail.pyc:47`<br>`hexm/client/gui/controller/zongmen/work/zongmen_work_assgin_main.pyc:187`<br>`hexm/client/gui/controller/zongmen/work/zongmen_work_detail_float.pyc:205` |
| B | `zongmen_npc_shop_conf` | `bin_table` | `int` | 1 | 直接 | `hexm/common/consts/zongmen_building_consts.pyc:56` |
| B | `zongmen_npc_shop_items_by_type` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/zongmen/buildings/zongmen_gongfa_book_shop.pyc:371` |
| B | `zongmen_npc_shop_items_stuff_id` | `bin_table` | `int` | 21 | 直接 | `hexm/client/gui/controller/zongmen/buildings/zongmen_gongfa_book_shop.pyc:202` |
| B | `zongmen_passive_skills` | `bin_table` | `str` | 601 | 直接 | `hexm/client/gui/controller/faction/faction_dizilu.pyc:534`<br>`hexm/client/gui/controller/zongmen/battle/zongmen_peiyang_npc.pyc:104,109`<br>`hexm/client/gui/controller/zongmen/battle_report/battle_report_detail.pyc:96,271,287,296,305,333`<br>`hexm/client/gui/controller/zongmen/battle_report/battle_report_initiative_skill.pyc:31`<br>`hexm/client/gui/controller/zongmen/battle_report/battle_report_panel_new.pyc:49,213,229,238,247,271`<br>`hexm/client/gui/controller/zongmen/battle_report/battle_report_passive_skill.pyc:37`<br>`hexm/client/gui/controller/zongmen/buildings/zongmen_skill_learning_float.pyc:374`<br>`hexm/client/gui/controller/zongmen/component/zongmen_card_item.pyc:127,553,752,900`<br>`hexm/client/gui/controller/zongmen/component/zongmen_skill_icon.pyc:137`<br>`hexm/client/gui/controller/zongmen/main/zongmen_jiban_school.pyc:80`<br>`hexm/client/gui/controller/zongmen/main/zongmen_shangzhen.pyc:137`<br>`hexm/client/gui/controller/zongmen/main/zongmen_skill_upgrade.pyc:178`<br>`hexm/client/gui/controller/zongmen/peiyang/zongmen_jiban_school.pyc:82`<br>`hexm/client/gui/controller/zongmen/peiyang/zongmen_jingmai_skill_info.pyc:186,317`<br>`hexm/client/gui/controller/zongmen/peiyang/zongmen_peiyang_info.pyc:964`<br>`hexm/client/gui/controller/zongmen/peiyang/zongmen_peiyang_jingmai.pyc:380`<br>`hexm/client/gui/controller/zongmen/peiyang/zongmen_skill_upgrade.pyc:183` |
| B | `zongmen_random_events` | `bin_table` | `int` | 20 | 直接 | `hexm/client/service/zongmen/handlers/zongmen_entity_handler.pyc:430,431`<br>`hexm/common/zongmen_components/imp_zongmen_random_event.pyc:89` |
| B | `zongmen_random_events_common` | `bin_table` | `int` | 1 | 直接 | `hexm/common/consts/zongmen_team_consts.pyc:269`<br>`hexm/client/gui/controller/faction/faction_event_main.pyc:565,567` |
| B | `zongmen_random_events_index` | `bin_table` | `str` | 50 | 直接 | `hexm/client/gui/controller/faction/faction_event_main.pyc:569,811` |
| B | `zongmen_random_events_limit` | `bin_table` | `int` | 2 | 直接 | `hexm/common/zongmen_components/imp_zongmen_random_event.pyc:80,135,136`<br>`hexm/client/gui/controller/faction/faction_event_main.pyc:939` |
| B | `zongmen_star_include_stuffs` | `bin_table` | `int` | 5 | 直接 | `hexm/client/gui/controller/zongmen/map/shangzong_map_data_unit.pyc:134` |
| B | `zongmen_team_buff` | `bin_table` | `int` | 23 | 直接 | `hexm/client/gui/controller/zongmen/main/zongmen_jiban_member.pyc:190`<br>`hexm/client/gui/controller/zongmen/main/zongmen_shangzhen.pyc:913,979`<br>`hexm/client/gui/controller/zongmen/peiyang/zongmen_jiban_member.pyc:189` |
| B | `zongmen_team_buff_index` | `bin_table` | `int` | 42 | 直接 | `hexm/common/consts/zongmen_team_consts.pyc:197` |
| B | `zongmen_team_power_common` | `bin_table` | `int` | 1 | 直接 | `hexm/common/zongmen_components/imp_zongmen_random_event.pyc:225` |
| B | `zongmen_team_school_buff` | `bin_table` | `int` | 3 | 直接 | `hexm/common/consts/zongmen_team_consts.pyc:240`<br>`hexm/client/gui/controller/zongmen/main/zongmen_jiban_school.pyc:65`<br>`hexm/client/gui/controller/zongmen/main/zongmen_shangzhen.pyc:954`<br>`hexm/client/gui/controller/zongmen/peiyang/zongmen_jiban_school.pyc:67` |

</details>

<details>
<summary>装备、宝石与方案（14）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `diamond_fangan` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/equip_new/equip_diamond.pyc:540` |
| A | `equip_refine_plan_cost` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/equip_new/equip_inherit.pyc:753`<br>`hexm/client/gui/controller/equip_new/equip_refine.pyc:663`<br>`hexm/client/gui/controller/equip_new/refine_inherit_float.pyc:420`<br>`hexm/client/gui/controller/equip_new/refine_switch.pyc:117` |
| B | `equip_auto_level_up_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/equip_new/equip_onekey_transform.pyc:171` |
| B | `equip_auto_level_up_data` | `bin_table` | `int` | 286 | 直接 | `hexm/client/gui/controller/bag_new/float_ui_manager.pyc:525`<br>`hexm/client/gui/controller/equip_new/equip_onekey_transform.pyc:98` |
| B | `equip_auto_level_up_stuff` | `bin_table` | `int` | 3 | 直接 | `hexm/client/gui/controller/equip_new/equip_onekey_transform.pyc:118` |
| B | `equip_auto_level_up_upgrade_stuff` | `bin_table` | `int` | 11 | 直接 | `hexm/client/gui/controller/equip_new/equip_onekey_transform.pyc:112` |
| B | `equip_error_stuff` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/equip/equip_attr_service.pyc:1014,1208`<br>`hexm/client/gui/controller/bag_new/equip_change_float.pyc:31` |
| B | `equip_kezi` | `bin_table` | `int` | 4 | 直接 | `hexm/client/gui/controller/bag_new/stuff_equip_info_float.pyc:1942`<br>`hexm/client/gui/controller/bag_new/stuff_info_float.pyc:2414`<br>`hexm/client/gui/controller/equip_new/equip_kezi.pyc:117,122,158,188,200,256,315` |
| B | `equip_rebuild` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/equip/equip_studio_service.pyc:296`<br>`hexm/client/gui/controller/chat/new_talk_popo/content_handler/content_component/rebuild_help.pyc:41`<br>`hexm/client/gui/controller/equip_workshop/equip_rebuild.pyc:118` |
| B | `equip_star_standard` | `bin_table` | `int` | 5 | 直接 | `hexm/client/service/equip/equip_attr_service.pyc:804`<br>`hexm/common/property_define/avatar/equips.pyc:649` |
| B | `equip_suit_table` | `bin_table` | `int` | 85 | 直接 | `hexm/client/manager/task_manager.pyc:1558` |
| B | `equip_suits_info` | `bin_table` | `int` | 120 | 直接 | `hexm/client/gui/controller/bag_new/stuff_equip_info_float.pyc:1495` |
| B | `equip_wenyang` | `bin_table` | `int` | 32 | 直接 | `hexm/client/gui/controller/cloth_new/cloth_utility.pyc:2577,2589`<br>`hexm/client/gui/controller/clothes3/wenyang_panel_choose.pyc:103`<br>`hexm/client/gui/controller/screenshot_new/screenshot_pendant.pyc:75` |
| B | `school_level_type_to_diamond` | `bin_table` | `str` | 54 | 直接 | `hexm/client/service/secret_book/secret_book_service.pyc:416,420`<br>`hexm/common/equip_attr_manager.pyc:1008` |

</details>

<details>
<summary>人物志、星阵与收藏（26）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| B | `books` | `bin_table` | `int` | 440 | 直接 | `hexm/client/manager/ui_manager.pyc:55,59,87`<br>`hexm/client/service/book/book_service.pyc:28,67,135,139,226,233`<br>`hexm/client/service/miaohui_toy/qimiaohui_service.pyc:796`<br>`hexm/client/service/tianjimilu/tianjimilu_service.pyc:87,116`<br>`hexm/client/gui/controller/book/book_content_panel.pyc:147,241`<br>`hexm/client/gui/controller/book/book_cover_panel.pyc:75`<br>`hexm/client/gui/controller/book/book_main_panel.pyc:77,446,457,458,509,513`<br>`hexm/client/gui/controller/send_gift/send_book_page.pyc:35`<br>`hexm/client/gui/controller/temple_fair/qimiaohui23/qimiaohui23_find_treasure_main_panel.pyc:355`<br>`hexm/client/gui/controller/tianjige/tianjimilu_main.pyc:227,2307,2308,2835,2839`<br>`hexm/client/gui/controller/tianjige/zdjs_old_item.pyc:576,578,580` |
| B | `collect_items` | `bin_table` | `int` | 17 | 直接 | `hexm/client/net/entities/avatar_members/imp_collection_progress.pyc:32`<br>`hexm/common/property_define/other_avatar/collection_progress.pyc:58,59,69,71,73,74,95,131,133,155,156,164` |
| B | `collect_type_items` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/collection/collect_service.pyc:24` |
| B | `renwuzhi_base_card_refresh` | `bin_table` | `int` | 64 | 直接 | `hexm/client/service/renwuzhi_task/renwuzhi_task_service.pyc:430`<br>`hexm/common/property_define/avatar/renwuzhi_draw_card.pyc:49,128` |
| B | `renwuzhi_base_card_reward` | `bin_table` | `int` | 98 | 直接 | `hexm/client/service/renwuzhi_task/renwuzhi_task_service.pyc:443,586`<br>`hexm/common/property_define/avatar/renwuzhi_draw_card.pyc:73,101,149`<br>`hexm/client/gui/controller/persona_draw_card/persona_base_card_float.pyc:215`<br>`hexm/client/gui/controller/persona_draw_card/persona_drawcard_main.pyc:427,2487,2490` |
| B | `renwuzhi_card_entry1_list` | `bin_table` | `int` | 28 | 直接 | `hexm/client/gui/controller/card_peiyang/renwuzhi_card_collection.pyc:59` |
| B | `renwuzhi_card_link_reverse` | `pyc_only` | `tuple` | 188 | 直接 | `hexm/common/renwuzhi/renwuzhi_card_manager.pyc:412` |
| B | `renwuzhi_card_miaowu_link_reverse` | `pyc_only` | `tuple` | 70 | 直接 | `hexm/common/renwuzhi/renwuzhi_card_manager.pyc:411` |
| B | `renwuzhi_card_miaowu_mapping` | `bin_table` | `int` | 1 | 直接 | `hexm/common/property_define/avatar/renwuzhi_card.pyc:261` |
| B | `renwuzhi_custom_goldcard` | `bin_table` | `int` | 1 | 直接 | `hexm/common/renwuzhi/renwuzhi_custom_surface.pyc:180`<br>`hexm/client/gui/controller/card_peiyang/component/renwuzhi_card_item.pyc:113` |
| B | `renwuzhi_fuben_data` | `bin_table` | `int` | 13 | 直接 | `hexm/client/gui/controller/persona/persona_makeup.pyc:125` |
| B | `renwuzhi_goods_price` | `bin_table` | `int` | 9 | 直接 | `hexm/client/service/renwuzhi_task/renwuzhi_task_service.pyc:571`<br>`hexm/client/gui/controller/persona_draw_card/persona_drawcard_add.pyc:232`<br>`hexm/client/gui/controller/persona_draw_card/persona_drawcard_buy.pyc:43,307`<br>`hexm/client/gui/controller/persona_draw_card/persona_drawcard_exchange.pyc:131`<br>`hexm/client/gui/controller/persona_draw_card/persona_drawcard_exchange_new.pyc:66`<br>`hexm/client/gui/controller/persona_draw_card/persona_drawcard_main.pyc:2960,2979,3012,3080` |
| B | `renwuzhi_story_task_data` | `bin_table` | `int` | 52 | 直接 | `hexm/client/gui/controller/card_peiyang/component/renwuzhi_card_detail_node.pyc:131` |
| B | `rwz_card_to_stuff` | `bin_table` | `int` | 422 | 直接 | `hexm/common/property_define/avatar/renwuzhi_card.pyc:418` |
| B | `tianjige_ming_sheng_clue_data` | `bin_table` | `int` | 18 | 直接 | `hexm/client/service/tianjige_mingsheng_photo/tianjige_mingsheng_service.pyc:133,144`<br>`hexm/client/gui/controller/chat/new_talk_popo/popo_component/mingsheng_for_help.pyc:82`<br>`hexm/client/gui/controller/tianjige/mingsheng/mingsheng_clue_get_bar.pyc:73`<br>`hexm/client/gui/controller/tianjige/mingsheng/mingsheng_clues.pyc:30` |
| B | `tianjige_ming_sheng_clue_type` | `bin_table` | `int` | 2 | 直接 | `hexm/client/service/tianjige_mingsheng_photo/tianjige_mingsheng_service.pyc:125` |
| B | `tianjige_ming_sheng_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/chat/new_talk_popo/popo_component/mingsheng_for_help.pyc:88`<br>`hexm/client/gui/controller/tianjige/mingsheng/mingsheng_clues.pyc:89,206`<br>`hexm/client/gui/controller/tianjige/mingsheng/mingsheng_postcard_collect.pyc:142`<br>`hexm/client/gui/controller/tianjige/mingsheng/mingsheng_review_photo.pyc:79` |
| B | `tianjige_ming_sheng_data` | `bin_table` | `int` | 6 | 直接 | `hexm/client/manager/entity_distance_detection/scene_photo_distance_manager.pyc:52`<br>`hexm/client/service/tianjige_mingsheng_photo/tianjige_mingsheng_service.pyc:98,286`<br>`hexm/client/gui/controller/chat/new_talk_popo/popo_component/mingsheng_for_help.pyc:30`<br>`hexm/client/gui/controller/tianjige/mingsheng/mingsheng_clue_get_bar.pyc:75`<br>`hexm/client/gui/controller/tianjige/mingsheng/mingsheng_clues.pyc:84,127`<br>`hexm/client/gui/controller/tianjige/mingsheng/mingsheng_review_photo.pyc:121,132,139`<br>`hexm/client/gui/controller/tianjige/mingsheng/mingsheng_show_photo.pyc:144`<br>`hexm/client/gui/controller/tianjige/mingsheng/mingsheng_take_photo.pyc:86`<br>`hexm/client/gui/controller/tianjige/tianjimilu_main.pyc:1450` |
| B | `tianjige_ming_sheng_event_to_clue_data` | `bin_table` | `str` | 18 | 直接 | `hexm/client/service/tianjige_mingsheng_photo/tianjige_mingsheng_service.pyc:127` |
| B | `tianjige_scenery` | `bin_table` | `int` | 27 | 直接 | `hexm/client/manager/entity_distance_detection/scene_photo_distance_manager.pyc:46`<br>`hexm/client/net/entities/avatar_members/imp_tianjige.pyc:37`<br>`hexm/client/service/scene_photo/scene_photo_service.pyc:51`<br>`hexm/client/service/tianjimilu/tianjimilu_service.pyc:93,124,386,535,537,550,619`<br>`hexm/common/misc.pyc:4330`<br>`hexm/client/gui/controller/adventure/adventure_detail.pyc:507`<br>`hexm/client/gui/controller/tianjige/tianjige_scene_clue.pyc:227,414,567,690,778,787`<br>`hexm/client/gui/controller/tianjige/tianjimilu_main.pyc:1098,2565`<br>`hexm/client/gui/controller/tianjige/zdjs_item.pyc:65`<br>`hexm/client/gui/controller/tianjige/zhidianjiangshan_main.pyc:359` |
| B | `tianjige_scenery_clue` | `bin_table` | `int` | 60 | 直接 | `hexm/client/service/tianjimilu/tianjimilu_service.pyc:385,513,531,549,626`<br>`hexm/common/misc.pyc:4334`<br>`hexm/client/gui/controller/tianjige/tianjige_scene_clue.pyc:81,254,563,718,768` |
| B | `tianjige_scenery_require` | `bin_table` | `int` | 10 | 直接 | `hexm/client/service/scene_photo/scene_photo_service.pyc:52` |
| B | `tianjimilu_collect_reward` | `bin_table` | `str` | 27 | 直接 | `hexm/client/service/tianjimilu/tianjimilu_service.pyc:166`<br>`hexm/client/gui/controller/tianjige/tianjimilu_main.pyc:100,2911` |
| B | `tianjimilu_miwen_boss` | `bin_table` | `int` | 8 | 直接 | `hexm/client/gui/controller/tianjige/tianjimilu_boss_item.pyc:207`<br>`hexm/client/gui/controller/tianjige/tianjimilu_main.pyc:2477` |
| B | `tianjimilu_miwen_dialog` | `bin_table` | `int` | 8 | 直接 | `hexm/client/service/tianjimilu/tianjimilu_service.pyc:248,488`<br>`hexm/client/gui/controller/tianjige/tianjimilu_boss_item.pyc:66` |
| B | `tianjimilu_story_flow_node_map` | `bin_table` | `int` | 863 | 直接 | `hexm/client/gui/controller/tianjige/tianjige_story_flow.pyc:75` |

</details>

<details>
<summary>神兵、龙栖石与商店（10）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `shenbing_sale_items` | `bin_table` | `int` | 36 | 直接 | `hexm/common/consts/sale_consts.pyc:208,225,230`<br>`hexm/common/property_define/avatar/sale.pyc:617,622` |
| A | `shenbing_sale_setting` | `bin_table` | `int` | 1 | 直接 | `hexm/common/property_define/avatar/sale.pyc:613` |
| A | `shenbing_shop_stuffs` | `bin_table` | `int` | 36 | 直接 | `hexm/client/service/artifact/artifact_shop_service.pyc:299` |
| B | `dragon_diamond_icon_star` | `bin_table` | `int` | 3 | 直接 | `hexm/client/service/artifact/longshouyu_service.pyc:282`<br>`hexm/client/gui/controller_new/controller_parts/longshouyu/lsy_detail.pyc:339,356` |
| B | `longshouyu_newsys_baozhuxilian` | `bin_table` | `int` | 4 | 直接 | `hexm/client/service/artifact/artifact_forge_service.pyc:816,823`<br>`hexm/client/gui/controller/equip_artifact/artifact_zlz_inlay.pyc:516`<br>`hexm/client/gui/controller/longshouyu/lsy_zlz_choose_view.pyc:56` |
| B | `longshouyu_newsys_chaijie` | `bin_table` | `int` | 4 | 直接 | `hexm/client/service/artifact/longshouyu_service.pyc:424,434` |
| B | `longshouyu_newsys_cuiling` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/artifact/artifact_forge_service.pyc:830,833,907,913`<br>`hexm/client/service/artifact/longshouyu_service.pyc:385,484,495`<br>`hexm/common/property_define/avatar/stuffs.pyc:2015,2057,2134` |
| B | `shenbing_auto_sell_stuff_nos` | `bin_table` | `int` | 32 | 直接 | `hexm/common/consts/sale_consts.pyc:238` |
| B | `zlz_passive_skill` | `bin_table` | `int` | 7 | 直接 | `hexm/client/service/artifact/artifact_forge_service.pyc:862,875,896`<br>`hexm/common/property_define/avatar/stuffs.pyc:2116` |
| B | `zlz_prob_up` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/artifact/longshouyu_service.pyc:546,550` |

</details>

<details>
<summary>战斗、伤害与首领（12）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `damage_stat_conf` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/damage_stat/damage_stat_service.pyc:128,407,408`<br>`hexm/client/gui/controller/team/team_favor_stat.pyc:310` |
| A | `damage_stat_spe` | `bin_table` | `int` | 9 | 直接 | `hexm/client/gui/controller/team/team_detail_stat.pyc:159` |
| A | `damage_stat_spe_from_type` | `bin_table` | `int` | 9 | 直接 | `hexm/client/gui/controller/team/team_detail_stat.pyc:178,179,276,277` |
| B | `auto_play_condition` | `bin_table` | `int` | 4 | 直接 | `hexm/client/gui/controller/player_info/player_info.pyc:922` |
| B | `boss_rage_buff` | `bin_table` | `int` | 6 | 直接 | `hexm/client/gui/controller/common/common_hp_bar.pyc:1505`<br>`hexm/client/gui/handler/hp_bar_handler.pyc:366,396` |
| B | `boss_stage` | `bin_table` | `int` | 19 | 直接 | `hexm/client/entity_new/monster/monster.pyc:243`<br>`hexm/client/entity_new/npc/battle_npc.pyc:344`<br>`hexm/common/ai_agents/server_monster_agent.pyc:1134` |
| B | `buff_index` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity_new/component/color/colorize.pyc:441` |
| B | `buff_info` | `bin_table` | `int` | 226 | 直接 | `hexm/client/service/buff_state/buff_state_service.pyc:89,161` |
| B | `buff_info_by_id` | `bin_table` | `int` | 226 | 直接 | `hexm/client/service/buff_state/buff_state_service.pyc:108,148,221,293` |
| B | `common_cost_buff` | `bin_table` | `int` | 4 | 直接 | `hexm/common/common_cost_handler.pyc:32` |
| B | `hit_params` | `bin_table` | `int` | 1 | 直接 | `hexm/common/combat/target_checker.pyc:44`<br>`hexm/common/datam_misc.pyc:189` |
| B | `hit_status_trans` | `bin_table` | `int` | 10 | 直接 | `hexm/common/combat/hit.pyc:66` |

</details>

<details>
<summary>正式副本与结算（12）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `dungeon_bot_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/bot/fellow_states/state_pause.pyc:14`<br>`hexm/client/service/bot/inst_states/state_pause.pyc:14` |
| A | `fuben_bot_roll_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/dungeon/dungeon_rolling_reward.pyc:87,267,1393` |
| A | `fuben_game_rule` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/bag/daibi_exchange_float.pyc:295`<br>`hexm/client/gui/controller/common/dead_page_new.pyc:315,802,852` |
| A | `fuben_zhuzhan_config` | `bin_table` | `int` | 1 | 直接 | `hexm/common/space_common.pyc:1752`<br>`hexm/client/gui/controller/dungeon/dungeon_large_scale_enter_apply.pyc:157,1307`<br>`hexm/client/gui/controller/dungeon/quick_menu_float.pyc:877,898,928`<br>`hexm/client/gui/controller/instance_guide/instance_boss_icon.pyc:85,128`<br>`hexm/client/gui/controller/instance_guide/instance_guide_main.pyc:181,986` |
| B | `fuben_double_client` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/instance/instance_service.pyc:33`<br>`hexm/client/gui/controller/instance_guide/instance_guide_main.pyc:586` |
| B | `hook_enhance` | `bin_table` | `int` | 10 | 直接 | `hexm/client/service/hook/hook_service.pyc:157,345`<br>`hexm/common/property_define/avatar/hook.pyc:26,46,54,82,86`<br>`hexm/common/property_define/avatar/jump.pyc:83`<br>`hexm/client/gui/controller/dungeon/hook_panel.pyc:449,503`<br>`hexm/client/gui/controller/skill/skill_move/skill_move_upgrade_hook.pyc:136,137` |
| B | `hook_param` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity_new/component/state/state_hook.pyc:263,636`<br>`hexm/client/service/hook/hook_service.pyc:44,128,205,313,364,378,408,429`<br>`hexm/client/gui/controller/dungeon/hook_panel.pyc:157,211,239,426`<br>`hexm/client/gui/controller/skill/common/skill_detail.pyc:514`<br>`hexm/client/gui/controller/skill/skill_move/skill_move_upgrade_hook.pyc:124` |
| B | `inst_all_leave_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/net/entities/avatar_members/imp_instance.pyc:245`<br>`hexm/client/gui/controller/dungeon/dungeon_leave_back.pyc:2019` |
| B | `wanfa_bfd_jlz` | `bin_table` | `int` | 3 | 直接 | `hexm/client/entity_new/component/wanfa/modules/bfd_jlz.pyc:13`<br>`hexm/client/manager/entity_distance_detection/interact_monster_distance_manager.pyc:60` |
| B | `wanfa_jqg_funv` | `bin_table` | `int` | 3 | 直接 | `hexm/client/entity_new/component/wanfa/modules/jqg_fn.pyc:44`<br>`hexm/client/entity_new/component/wanfa/modules/jqg_zwg.pyc:33`<br>`hexm/client/gui/controller/fuben/jqg/jqg_fn.pyc:69` |
| B | `wanfa_jqg_lqh` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity_new/component/wanfa/modules/jqg_lqh.pyc:15` |
| B | `wanfa_jqg_zwg` | `bin_table` | `int` | 3 | 直接 | `hexm/client/gui/controller/fuben/jqg/jqg_zwg.pyc:57` |

</details>

<details>
<summary>队伍与匹配（5）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| B | `conduct` | `bin_table` | `str` | 10 | 直接 | `hexm/client/entity/component/misc/misc.pyc:558`<br>`hexm/client/entity_new/component/misc/misc.pyc:599`<br>`hexm/client/gui/controller/conduct/conduct_tip.pyc:40`<br>`hexm/client/gui/handler/common.pyc:1221` |
| B | `match_team_config` | `bin_table` | `int` | 31 | 直接 | `hexm/client/service/lunjian/lunjian_5v5_handler.pyc:308`<br>`hexm/client/service/match_playoff/match_playoff_service.pyc:604,610,616`<br>`hexm/client/service/yimeng_match/handlers/wdjh_enroll_handler.pyc:59,136,137,143,144`<br>`hexm/client/gui/controller/chat_group/chat_group_edit_main.pyc:111`<br>`hexm/client/gui/controller/friend2/friend_list_recent_type.pyc:270`<br>`hexm/client/gui/controller/lunjian_tianxia/lunjian_tx_add_member.pyc:42,283`<br>`hexm/client/gui/controller/lunjian_tianxia/lunjian_tx_create_team.pyc:67,78,119,152,170`<br>`hexm/client/gui/controller/lunjian_tianxia/lunjian_tx_modify_team_name.pyc:39`<br>`hexm/client/gui/controller/lunjian_tianxia/lunjian_tx_team_info.pyc:115`<br>`hexm/client/gui/controller/lunjian_tianxia/lunjian_tx_team_list.pyc:817,878`<br>`hexm/client/gui/controller/yimeng_match/wdjh_add_member.pyc:190`<br>`hexm/client/gui/controller/yimeng_match/wdjh_team_create.pyc:68`<br>`hexm/client/gui/controller/yimeng_match/wdjh_team_member.pyc:436,437` |
| B | `team_add_data` | `bin_table` | `int` | 63 | 直接 | `hexm/client/gui/controller/team/team_addition.pyc:61`<br>`hexm/client/gui/controller/team/team_addition_all.pyc:33`<br>`hexm/client/gui/controller/team/team_addition_btn.pyc:46` |
| B | `team_school_to_tag` | `bin_table` | `int` | 10 | 直接 | `hexm/client/gui/controller/chat/new_talk_popo/content_handler/content_component/apply_team.pyc:131`<br>`hexm/client/gui/controller/team/team_list.pyc:942,1334`<br>`hexm/client/gui/controller/team/team_main.pyc:847` |
| B | `waiting_match_param` | `bin_table` | `int` | 1 | 直接 | `hexm/common/game_forbidden_rule.pyc:354`<br>`hexm/client/gui/controller/hud_match/match_handlers/match_handler_base.pyc:68,103,115,123` |

</details>

<details>
<summary>论剑、战场与剑冢（20）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `match_param_multi` | `bin_table` | `int` | 50 | 直接 | `hexm/client/manager/match_manager.pyc:357` |
| A | `wanfa_common_events` | `bin_table` | `str` | 309 | 直接 | `hexm/client/entity/component/common_play_wanfa/wanfa.pyc:88`<br>`hexm/client/entity_new/component/common_play/common_play.pyc:81` |
| A | `wanfa_events` | `bin_table` | `str` | 1293 | 直接 | `hexm/client/world/wanfa_event_handler.pyc:105,152`<br>`hexm/client/gui/controller/common_page/common_result_ui.pyc:422`<br>`hexm/client/gui/controller/delicious_dish/delicious_dish_result.pyc:113`<br>`hexm/client/gui/controller/tongqu/jiyuchengshan_result.pyc:217` |
| B | `arena_battle` | `bin_table` | `int` | 2 | 直接 | `hexm/client/manager/npc_func.pyc:664`<br>`hexm/client/service/arena/arena_service.pyc:595,598`<br>`hexm/client/world/worldm.pyc:1819` |
| B | `battle_grounds_underground` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/battle_grounds/handlers/misc_handler.pyc:38,50,85,108,124,133` |
| B | `battle_grounds_underground_typical` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/battle_grounds/handlers/misc_handler.pyc:71` |
| B | `battlefield_hangup` | `bin_table` | `int` | 2 | 直接 | `hexm/client/entity_new/component/combat/state_check.pyc:81,106,115,125`<br>`hexm/client/service/battle_field/battle_field_service.pyc:508`<br>`hexm/client/service/battle_field/battle_new_service.pyc:512`<br>`hexm/client/service/battle_moba/battle_moba_service.pyc:606` |
| B | `pvp_box` | `bin_table` | `int` | 94 | 直接 | `hexm/client/service/aojian/aojian_service.pyc:204,468`<br>`hexm/client/gui/controller/aojian/aojian_task.pyc:861,1235`<br>`hexm/client/gui/controller/aojian/aojian_zhanxun_widget.pyc:160,284,373` |
| B | `pvp_level_season` | `bin_table` | `int` | 3 | 直接 | `hexm/client/service/aojian/aojian_service.pyc:243,291`<br>`hexm/client/service/charge/charge_service.pyc:1094`<br>`hexm/client/gui/controller/aojian/aojian_buy_dialog.pyc:154`<br>`hexm/client/gui/controller/aojian/aojian_main.pyc:718,795,887,899`<br>`hexm/client/gui/controller/aojian/aojian_task.pyc:1028,1038,1076,1139,1184,1291,1294,1297`<br>`hexm/client/gui/controller/aojian/aojian_zhanxun_widget.pyc:309,312,315`<br>`hexm/client/gui/controller/perk/welfare_aojian_bp_widget.pyc:80,106`<br>`hexm/client/gui/controller/perk/welfare_zhanxun_widget.pyc:310,391` |
| B | `pvp_season_reward10` | `bin_table` | `int` | 30 | 直接 | `hexm/client/service/aojian/aojian_service.pyc:554`<br>`hexm/common/consts/pvp_level_const.pyc:122` |
| B | `pvp_season_reward12` | `bin_table` | `int` | 30 | 直接 | `hexm/client/service/aojian/aojian_service.pyc:556`<br>`hexm/common/consts/pvp_level_const.pyc:124` |
| B | `pvp_season_reward2` | `bin_table` | `int` | 30 | 直接 | `hexm/client/service/aojian/aojian_service.pyc:546`<br>`hexm/common/consts/pvp_level_const.pyc:114` |
| B | `pvp_season_reward4` | `bin_table` | `int` | 30 | 直接 | `hexm/client/service/aojian/aojian_service.pyc:548`<br>`hexm/common/consts/pvp_level_const.pyc:116` |
| B | `pvp_season_reward6` | `bin_table` | `int` | 30 | 直接 | `hexm/client/service/aojian/aojian_service.pyc:550`<br>`hexm/common/consts/pvp_level_const.pyc:118` |
| B | `pvp_season_reward8` | `bin_table` | `int` | 30 | 直接 | `hexm/client/service/aojian/aojian_service.pyc:552`<br>`hexm/common/consts/pvp_level_const.pyc:120` |
| B | `pvp_state` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/faction/player_handler/player_faction_handler.pyc:491,1000`<br>`hexm/client/service/skills/skill_use_handler.pyc:174`<br>`hexm/client/gui/controller/pvp_setting/pvp_setting.pyc:118` |
| B | `pvp_task` | `bin_table` | `int` | 69 | 直接 | `hexm/client/service/aojian/aojian_service.pyc:201`<br>`hexm/common/consts/pvp_level_const.pyc:77`<br>`hexm/client/gui/controller/aojian/aojian_main.pyc:112`<br>`hexm/client/gui/controller/aojian/aojian_task.pyc:142` |
| B | `pvp_vip_special_reward` | `bin_table` | `int` | 2 | 直接 | `hexm/client/gui/controller/aojian/aojian_battle_pass_rebate.pyc:548`<br>`hexm/client/gui/controller/aojian/aojian_battle_pass_rebate_new.pyc:283,972`<br>`hexm/client/gui/controller/aojian/aojian_zhanxun_widget.pyc:239`<br>`hexm/client/gui/controller/aojian/new_aojian_battlepass_reward.pyc:379`<br>`hexm/client/gui/controller/perk/welfare_zhanxun_widget.pyc:199`<br>`hexm/client/gui/controller/tehui_banner/tehui_banner.pyc:685` |
| B | `school_pvp_npc` | `bin_table` | `int` | 9 | 直接 | `hexm/client/entity_new/npc/battle_npc.pyc:484` |
| B | `zhulu_season_time` | `bin_table` | `int` | 20 | 直接 | `hexm/common/misc.pyc:4207` |

</details>

<details>
<summary>帮派与势力（52）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `guild_bank_conf` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/guild/guild_bank_handler.pyc:135,154,230,263,266,371,372,386`<br>`hexm/common/guild_components/imp_guild_bank.pyc:25,181,254`<br>`hexm/client/gui/controller/guild_bank/guild_bank_help_tip_view.pyc:101,103` |
| A | `guild_bank_stuffs` | `bin_table` | `int` | 248 | 直接 | `hexm/common/guild_components/imp_guild_bank.pyc:32,34,54,58,136,140` |
| A | `guild_bank_type_stuffs` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/guild/guild_bank_handler.pyc:280` |
| A | `guild_battle2_base` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity_new/component/billboard/handlers/stronghold_handler.pyc:76`<br>`hexm/client/service/guild/guild_battle_service.pyc:41,238,531,536`<br>`hexm/client/service/guild/handlers/guild_battle_info_handler.pyc:133`<br>`hexm/common/consts/guild_misc_consts.pyc:41`<br>`hexm/common/property_define/avatar/guild.pyc:166,338,2274,4287,4514`<br>`hexm/client/gui/controller/guild/guild_pozhen/guild_pozhen_top.pyc:119`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_free.pyc:124`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_info.pyc:472,609`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_match.pyc:391`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_shop.pyc:116`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_stronghold_item.pyc:174`<br>`hexm/client/gui/controller/interaction/handler/guild_battle_handler.pyc:36,55`<br>`hexm/client/gui/controller/interaction/interact_com.pyc:1914`<br>`hexm/client/gui/controller/small_map/area_map.pyc:2571` |
| A | `guild_battle2_rewards` | `bin_table` | `int` | 12 | 直接 | `hexm/common/property_define/avatar/guild.pyc:172` |
| A | `guild_force_battle_effect` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity/mechanism/stronghold.pyc:96,99`<br>`hexm/client/entity_new/npc/handlers/stronghold_handler.pyc:68,73` |
| A | `guild_force_battle_guest_buff` | `bin_table` | `int` | 4 | 直接 | `hexm/common/guild_components/imp_guild_force_battle_guest.pyc:110,112,114`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_match.pyc:405,407` |
| B | `citan_base_data` | `bin_table` | `int` | 1 | 直接 | `hexm/common/property_define/avatar/guild.pyc:1200` |
| B | `faction_camp` | `bin_table` | `int` | 68 | 直接 | `hexm/client/service/faction/faction_monster_service.pyc:37,77,128`<br>`hexm/client/service/faction/faction_npc_service.pyc:27`<br>`hexm/client/service/faction/player_handler/monster_faction_handler.pyc:21`<br>`hexm/client/service/faction/player_handler/npc_faction_handler.pyc:42`<br>`hexm/client/service/faction/player_handler/player_faction_handler.pyc:80,610`<br>`hexm/common/consts/faction_consts.pyc:36` |
| B | `force_advantage_level` | `bin_table` | `int` | 5 | 直接 | `hexm/client/manager/forces_battle_manager.pyc:291,292,295,296` |
| B | `force_backup_task` | `bin_table` | `int` | 4 | 直接 | `hexm/client/manager/task_manager.pyc:96`<br>`hexm/client/gui/controller/forces/force_battle/force_battle_task_float.pyc:105,106,171`<br>`hexm/client/gui/controller/guild/guild_activity_handler.pyc:592,608`<br>`hexm/client/gui/controller/guild/guild_const_and_util.pyc:911` |
| B | `force_faction_config` | `bin_table` | `int` | 2 | 直接 | `hexm/common/consts/npc_forces_pvp_consts.pyc:13` |
| B | `force_guild_friend` | `bin_table` | `int` | 5 | 直接 | `hexm/common/misc.pyc:2278`<br>`hexm/client/gui/controller/forces/force_battle/force_score_rank.pyc:282,319,359,397`<br>`hexm/client/gui/controller/forces/force_battle/force_score_rank_sub.pyc:271,322`<br>`hexm/client/gui/controller/forces/forces_battle_history.pyc:541,564`<br>`hexm/client/gui/controller/forces/forces_battlepage.pyc:636,672`<br>`hexm/client/gui/controller/forces/forces_guild.pyc:137,143,151,277`<br>`hexm/client/gui/controller/forces/forces_guild_list.pyc:54,184`<br>`hexm/client/gui/controller/rank/list_data_helper.pyc:284`<br>`hexm/client/gui/controller/rank/self_data_helper.pyc:355`<br>`hexm/client/gui/controller_new/controller_parts/forces_new/forces_playoffpage.pyc:490,514` |
| B | `force_in_effect` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity/npc/collect.pyc:154,190,220` |
| B | `force_in_event` | `bin_table` | `int` | 5 | 直接 | `hexm/client/gui/controller/forces/force_battle/force_battle_kill_tip.pyc:523,530,536` |
| B | `force_land_exclude_components` | `bin_table` | `str` | 143 | 直接 | `hexm/client/entity/interact_com/component/distance/interact_com_distance.pyc:36` |
| B | `force_panacea_task` | `bin_table` | `int` | 4 | 直接 | `hexm/client/manager/forces_battle_manager.pyc:265,267`<br>`hexm/client/manager/task_manager.pyc:96`<br>`hexm/client/gui/controller/forces/force_battle/force_battle_task_float.pyc:125,126`<br>`hexm/client/gui/controller/guild/guild_drug_task_float.pyc:68,120` |
| B | `force_richang_task` | `bin_table` | `int` | 24 | 直接 | `hexm/client/gui/controller/forces/forces_base.pyc:41` |
| B | `force_weishi` | `bin_table` | `int` | 6 | 直接 | `hexm/client/manager/forces_battle_manager.pyc:302,303,304,308` |
| B | `forces_all_events` | `bin_table` | `int` | 24 | 直接 | `hexm/client/service/forces/forces_service.pyc:976,1038`<br>`hexm/client/gui/controller/forces/forces_mainpage.pyc:107,156,183,192,208,286,440`<br>`hexm/client/gui/controller/forces/forces_task_tip.pyc:189,220`<br>`hexm/client/gui/handler/forces_handler.pyc:43,58,76,92` |
| B | `forces_big_event` | `bin_table` | `int` | 43 | 直接 | `hexm/client/gui/controller/forces/forces_event_float.pyc:176` |
| B | `forces_dialogs` | `bin_table` | `int` | 13 | 直接 | `hexm/common/misc.pyc:841` |
| B | `forces_event_statistics` | `bin_table` | `int` | 31 | 直接 | `hexm/client/gui/controller/forces/forces_task_tip.pyc:96` |
| B | `forces_friend` | `bin_table` | `int` | 85 | 直接 | `hexm/client/manager/forces_battle_manager.pyc:334`<br>`hexm/common/misc.pyc:2264`<br>`hexm/client/gui/controller/forces/forces_guest.pyc:290` |
| B | `forces_player_init` | `bin_table` | `int` | 20 | 直接 | `hexm/client/service/forces/forces_service.pyc:518` |
| B | `forces_relation` | `bin_table` | `int` | 20 | 直接 | `hexm/client/service/forces/forces_service.pyc:1051`<br>`hexm/client/gui/controller/forces/forces_personalpage.pyc:674` |
| B | `forces_relation_args` | `bin_table` | `int` | 7 | 直接 | `hexm/client/service/faction/faction_service.pyc:190`<br>`hexm/client/service/forces/forces_service.pyc:564,565,568,576,581`<br>`hexm/common/misc.pyc:2593`<br>`hexm/client/gui/controller/common/forces_float.pyc:69`<br>`hexm/client/gui/controller/forces/forces_base.pyc:130`<br>`hexm/client/gui/controller/forces/forces_detail_float.pyc:112`<br>`hexm/client/gui/controller/forces/forces_guest.pyc:164`<br>`hexm/client/gui/controller/forces/forces_player_float.pyc:46` |
| B | `guild_badge_property` | `bin_table` | `int` | 27 | 直接 | `hexm/client/entity/component/billboard/interactcom.pyc:218,544`<br>`hexm/client/entity/component/billboard/player.pyc:152`<br>`hexm/client/entity_new/component/billboard/player.pyc:834`<br>`hexm/client/service/chat/chat_custom_service.pyc:202`<br>`hexm/client/gui/controller/chuchen/chuchen_bangpai_view.pyc:308`<br>`hexm/client/gui/controller/guild/guild_badge_design_popup.pyc:130,163,193,194,263,293,335`<br>`hexm/client/gui/controller/guild/guild_badge_select_float.pyc:47,132,176,279`<br>`hexm/client/gui/controller/guild/guild_const_and_util.pyc:105,113,150,161,172`<br>`hexm/client/gui/controller/guild/guild_info_panel.pyc:285`<br>`hexm/client/gui/controller/guild/guild_miaohui/guild_miaohui_rank_all_handler.pyc:141`<br>`hexm/client/gui/controller/guild/guild_miaohui/guild_miaohui_rank_us_handler.pyc:99`<br>`hexm/client/gui/controller/guild_battle_new/guild_battle_agenda_widget.pyc:62`<br>`hexm/client/gui/controller_new/controller_parts/guild/guild_info_page.pyc:404` |
| B | `guild_bank_reward` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/guild/guild_bank_handler.pyc:482,486,487` |
| B | `guild_battle2_boss` | `bin_table` | `int` | 115 | 直接 | `hexm/client/gui/controller/guild_battle2/guild_battle_kill_tip.pyc:253` |
| B | `guild_battle2_cook_guest_skill` | `bin_table` | `int` | 9 | 直接 | `hexm/client/service/delivery/delivery_guild_battle_service.pyc:49,77,98`<br>`hexm/client/gui/controller/guild/guild_delivery/guild_delivery_page.pyc:72`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_force_skill.pyc:51`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_force_skill_float.pyc:116` |
| B | `guild_battle2_cook_npc` | `bin_table` | `int` | 5 | 直接 | `hexm/client/gui/controller/guild/guild_delivery/guild_delivery_page.pyc:125,143,403`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_force_skill_float.pyc:39,183` |
| B | `guild_battle2_dungeon` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/guild/guild_battle_dungeon_service.pyc:36,43,51,79,103,107,131,158,220,231`<br>`hexm/common/property_define/avatar/guild.pyc:4717,4719,4721,4722,4728,4729,4733,4734,4735,4736,4737,4749,4756,4757`<br>`hexm/common/space_common.pyc:1419,1427`<br>`hexm/client/gui/controller/function_panel/activity_guild_battle_dungeon_handler.pyc:25`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_dungeon/guild_battle_dungeon.pyc:123`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_dungeon/guild_battle_dungeon_show.pyc:82` |
| B | `guild_battle2_interact` | `bin_table` | `str` | 5 | 直接 | `hexm/client/entity/interact_com/interact_com_entity.pyc:1063` |
| B | `guild_battle2_ride_rate` | `bin_table` | `int` | 5 | 直接 | `hexm/client/gui/controller/guild_battle2/guild_battle_dungeon/guild_battle_dungeon.pyc:471` |
| B | `guild_battle2_secret_treasure` | `bin_table` | `int` | 61 | 直接 | `hexm/common/property_define/avatar/guild.pyc:4511` |
| B | `guild_battle2_shop` | `bin_table` | `int` | 7 | 直接 | `hexm/client/gui/controller/guild_battle2/guild_battle_shop.pyc:170,353,472` |
| B | `guild_battle2_stronghold_position` | `bin_table` | `int` | 6 | 直接 | `hexm/client/entity_new/component/billboard/handlers/stronghold_handler.pyc:223`<br>`hexm/client/manager/entity_distance_detection/stronghold_distance_manager.pyc:93`<br>`hexm/client/service/guild/guild_battle_service.pyc:306,461`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_kill_tip.pyc:245`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_shop.pyc:268,422`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_stronghold_list.pyc:12`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_stronghold_new.pyc:15,59,79,92`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_stronghold_single.pyc:18`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_tip.pyc:325,357,362`<br>`hexm/client/gui/controller/small_map/area_map.pyc:651,1623`<br>`hexm/client/gui/controller/small_map/elem/stronghold_elem2.pyc:56,64,70` |
| B | `guild_battle2_treasure` | `bin_table` | `int` | 10 | 直接 | `hexm/common/property_define/avatar/guild.pyc:178` |
| B | `guild_bonus` | `bin_table` | `int` | 8 | 直接 | `hexm/client/gui/controller/guild/guild_welfare_handler.pyc:89,90,144`<br>`hexm/client/gui/controller_new/controller_parts/guild/guild_welfare_page.pyc:396` |
| B | `guild_boss_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/manager/summer_entrance_manager.pyc:98`<br>`hexm/client/service/guild/guild_boss_service.pyc:234,256`<br>`hexm/common/property_define/avatar/guild.pyc:5261`<br>`hexm/client/gui/controller/function_panel/activity_guild_boss_handler.pyc:56`<br>`hexm/client/gui/controller/guild_boss/guild_boss_main.pyc:94,230`<br>`hexm/client/gui/controller/guild_boss/guild_boss_result.pyc:217,237` |
| B | `guild_force_battle_mingxin` | `bin_table` | `int` | 7 | 直接 | `hexm/common/property_define/avatar/guild.pyc:181`<br>`hexm/client/gui/controller/guild_battle/guild_battle_minxin.pyc:15,81,92,94,104,113,116,117` |
| B | `guild_force_follower_exp` | `bin_table` | `int` | 6 | 直接 | `hexm/common/property_define/avatar/guild.pyc:1022` |
| B | `guild_force_follower_info` | `bin_table` | `int` | 29 | 直接 | `hexm/client/service/guild/guild_declare_service.pyc:300`<br>`hexm/client/service/guild/guild_feast_handler.pyc:294,323,324,328,342`<br>`hexm/common/guild_components/imp_guild_force_battle_guest.pyc:92,107`<br>`hexm/common/property_define/avatar/guild.pyc:957,1651,1683`<br>`hexm/client/gui/controller/chat/new_talk_popo/content_handler/content_component/guild_feast.pyc:42`<br>`hexm/client/gui/controller/guild/guild_const_and_util.pyc:192,197,272,281,294,299,313,440,541,652,654,673,690,705,719,1193,1237,1242,1248`<br>`hexm/client/gui/controller/guild/guild_declare/guild_declare_page.pyc:32,60,104,112,138,339,351`<br>`hexm/client/gui/controller/guild/guild_delivery/guild_delivery_page.pyc:50,61,402,430`<br>`hexm/client/gui/controller/guild/guild_delivery/guild_delivery_skill_detail.pyc:44,52,123,221,236,265`<br>`hexm/client/gui/controller/guild/guild_feast_follower_item.pyc:92,106,169,175,181`<br>`hexm/client/gui/controller/guild/guild_feast_npc_request.pyc:48,84,91,103`<br>`hexm/client/gui/controller/guild/guild_feast_popup.pyc:132,134`<br>`hexm/client/gui/controller/guild/guild_feast_submit.pyc:213`<br>`hexm/client/gui/controller/guild/guild_feast_submit_new.pyc:328`<br>`hexm/client/gui/controller/guild/guild_follower_detail.pyc:51,59,142,174,184,268,324,328,357,365,452,482,499,511,555,566,602`<br>`hexm/client/gui/controller/guild/guild_force_handler_for_normal_new.pyc:269,276,486,615,723,724,728,760,766,785,874,879,917`<br>`hexm/client/gui/controller/guild/guild_force_stage_item.pyc:157`<br>`hexm/client/gui/controller/guild/guild_pozhen/guild_pozhen_feast_submit.pyc:326,333`<br>`hexm/client/gui/controller/guild/guild_pozhen/guild_pozhen_follower_detail.pyc:53,61,157,189,199,301,306,365,369,398,406,485,513,529,541,570,586,626,635,683`<br>`hexm/client/gui/controller/guild/guild_pozhen/guild_pozhen_page.pyc:88,94,140,147,154,174,212,217,396`<br>`hexm/client/gui/controller/guild/guild_pozhen/guild_pozhen_top.pyc:45,100`<br>`hexm/client/gui/controller/guild/guild_shop_follower_detail.pyc:48`<br>`hexm/client/gui/controller/guild/guild_shop_popup2.pyc:42,245`<br>`hexm/client/gui/controller/guild/guild_skill_learning2.pyc:452,487`<br>`hexm/client/gui/controller/guild/guild_skill_max_level_tip_float.pyc:42`<br>`hexm/client/gui/controller/guild/guild_welfare_handler.pyc:271`<br>`hexm/client/gui/controller/guild_assault/guild_assault_info.pyc:262`<br>`hexm/client/gui/controller/guild_assault/guild_assault_info_new.pyc:196`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_force_skill_float.pyc:176`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_free.pyc:296`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_match.pyc:173,205,411`<br>`hexm/client/gui/controller/mini_task_panel/ui_handler/click_handler/guild_feast.pyc:14`<br>`hexm/client/gui/controller/mini_task_panel/ui_handler/click_handler/guild_pozhen_feast.pyc:13`<br>`hexm/client/gui/controller_new/controller_parts/guild/guild_force_page.pyc:209,388,454,532,538,564,570,590,661,666,708`<br>`hexm/client/gui/controller_new/controller_parts/guild/guild_welfare_page.pyc:186` |
| B | `guild_force_follower_stuff_exp` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/guild/guild_upgrade_follower_items.pyc:61,62,130` |
| B | `guild_mall_info` | `bin_table` | `int` | 1 | 直接 | `hexm/common/property_define/avatar/guild.pyc:897` |
| B | `guild_mall_prop` | `bin_table` | `int` | 67 | 直接 | `hexm/common/property_define/avatar/guild.pyc:894,3390,3403,3439,6473`<br>`hexm/client/gui/controller/band/band_market.pyc:94`<br>`hexm/client/gui/controller/guild/guild_const_and_util.pyc:121,125,374,474,755`<br>`hexm/client/gui/controller/guild/guild_delivery/guild_delivery_skill_detail.pyc:103`<br>`hexm/client/gui/controller/guild/guild_follower_detail.pyc:122`<br>`hexm/client/gui/controller/guild/guild_pozhen/guild_pozhen_follower_detail.pyc:137`<br>`hexm/client/gui/controller/guild/guild_shop_items.pyc:84`<br>`hexm/client/gui/controller/guild/guild_shop_popup2.pyc:166,386` |
| B | `guild_week_report_reward` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/guild_week_report/guild_week_report_pozhen.pyc:147` |
| B | `guild_xingshang_refresh` | `bin_table` | `int` | 9 | 直接 | `hexm/client/service/yabiao/yabiao_service.pyc:368` |
| B | `guild_xingshang_stuff` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/yabiao/yabiao_service.pyc:348` |
| B | `init_force_region` | `bin_table` | `int` | 16 | 直接 | `hexm/client/manager/forces_battle_manager.pyc:167,248`<br>`hexm/client/service/forces/forces_service.pyc:830,855`<br>`hexm/client/gui/controller/forces/forces_map.pyc:385,430,453,472,492,512`<br>`hexm/client/gui/controller/forces/forces_map_search.pyc:247`<br>`hexm/client/gui/controller/forces/forces_vote.pyc:257`<br>`hexm/client/gui/controller/forces/forces_vote_list.pyc:142`<br>`hexm/client/gui/controller/forces/forces_vote_map.pyc:84,136` |
| B | `task_final_force` | `bin_table` | `int` | 15 | 直接 | `hexm/client/gui/handler/forces_handler.pyc:55,57,73,75` |

</details>

<details>
<summary>社交、师徒与门派日常（17）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| B | `buff_friend` | `bin_table` | `int` | 94 | 直接 | `hexm/client/service/faction/player_handler/player_faction_handler.pyc:523,1032` |
| B | `chat_forbid_dec_info` | `bin_table` | `int` | 16 | 直接 | `hexm/client/manager/chat_forbid_manager.pyc:118` |
| B | `chat_forbid_money` | `bin_table` | `int` | 3 | 直接 | `hexm/common/consts/chat_consts.pyc:622` |
| B | `chat_max_count` | `bin_table` | `int` | 15 | 直接 | `hexm/client/util/util.pyc:418` |
| B | `follow_shield_conf` | `bin_table` | `int` | 3 | 直接 | `hexm/client/service/follow/follow_service.pyc:46` |
| B | `forbid_chat_types` | `bin_table` | `int` | 7 | 直接 | `hexm/client/service/chat/chat_service.pyc:67` |
| B | `huashan_chuangong_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/huashan_chuangong/huashan_chuangong_service.pyc:42` |
| B | `jieyi_fuben_score_mode` | `bin_table` | `int` | 4 | 直接 | `hexm/client/gui/controller/jieyi/jieyi_task_activity_process.pyc:85`<br>`hexm/client/gui/controller/jieyi/jieyi_task_jianghujishi_process.pyc:68` |
| B | `jieyi_recalculate` | `bin_table` | `int` | 1 | 直接 | `hexm/common/misc.pyc:2439,2441,2445,2447` |
| B | `jieyi_server_days_mode` | `bin_table` | `int` | 76 | 直接 | `hexm/common/misc.pyc:2336,2338,2351,2352,2354` |
| B | `meditate_config` | `bin_table` | `int` | 2 | 直接 | `hexm/client/manager/entity_distance_detection/scene_photo_distance_manager.pyc:100`<br>`hexm/client/manager/entity_distance_detection/view_spot_distance_manager.pyc:88`<br>`hexm/client/service/view_spot/view_spot_service.pyc:58`<br>`hexm/common/property_define/avatar/meditate.pyc:37` |
| B | `meditate_events` | `bin_table` | `int` | 149 | 直接 | `hexm/client/service/tianjimilu/tianjimilu_service.pyc:89,118`<br>`hexm/common/misc.pyc:4249`<br>`hexm/client/gui/controller/adventure/adventure_detail.pyc:298`<br>`hexm/client/gui/controller/tianjige/tianjimilu_main.pyc:975,2353` |
| B | `meditate_resorts` | `bin_table` | `int` | 73 | 直接 | `hexm/client/manager/entity_distance_detection/scene_photo_distance_manager.pyc:85`<br>`hexm/client/manager/entity_distance_detection/view_spot_distance_manager.pyc:50,73`<br>`hexm/client/service/view_spot/view_spot_service.pyc:116,176`<br>`hexm/common/property_define/avatar/meditate.pyc:36`<br>`hexm/client/gui/controller/message_board/view_spot_message_board.pyc:119` |
| B | `school_building` | `bin_table` | `str` | 60 | 直接 | `hexm/client/gui/controller/master_homegate/master_build_js.pyc:68,242,270`<br>`hexm/client/gui/controller/master_homegate/master_build_pb.pyc:210`<br>`hexm/client/gui/controller/master_homegate/master_donate.pyc:329`<br>`hexm/client/gui/controller/master_homegate/master_donate_js.pyc:282,313`<br>`hexm/client/gui/controller/master_homegate/master_score_detail.pyc:81,119`<br>`hexm/client/gui/handler/reward.pyc:696` |
| B | `school_donate` | `bin_table` | `str` | 54 | 直接 | `hexm/common/property_define/avatar/school_play.pyc:234`<br>`hexm/client/gui/controller/master_homegate/master_donate.pyc:237`<br>`hexm/client/gui/controller/master_homegate/master_donate_js.pyc:223` |
| B | `school_play_data` | `bin_table` | `int` | 200 | 直接 | `hexm/client/service/school_play/school_play_service.pyc:88,93`<br>`hexm/common/property_define/avatar/player_base.pyc:257,432`<br>`hexm/common/property_define/avatar/school_play.pyc:62,101`<br>`hexm/client/gui/controller/bag/float_ui_manager.pyc:55`<br>`hexm/client/gui/controller/bag_new/stuff_func.pyc:46`<br>`hexm/client/gui/controller/master_homegate/master_score_detail.pyc:95` |
| B | `school_play_time` | `bin_table` | `int` | 3 | 直接 | `hexm/common/property_define/avatar/school_play.pyc:145,159`<br>`hexm/client/gui/controller/master_homegate/master_build_pb.pyc:166`<br>`hexm/client/gui/controller/master_homegate/master_donate.pyc:207`<br>`hexm/client/gui/controller/master_homegate/master_donate_js.pyc:168` |

</details>

<details>
<summary>日常、活跃与奖励（18）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `rewards_switch` | `bin_table` | `str` | 379 | 直接 | `hexm/common/datam_misc.pyc:392` |
| A | `rewards_switch_index` | `pyc_only` | `str` | 1 | 直接 | `hexm/common/datam_misc.pyc:371` |
| B | `afk_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/back/back_service.pyc:249`<br>`hexm/common/property_define/avatar/afk_player.pyc:39,42,43,120` |
| B | `afk_day_reward` | `bin_table` | `int` | 7 | 直接 | `hexm/client/service/back/back_service.pyc:233,243,257,277`<br>`hexm/common/property_define/avatar/afk_player.pyc:102`<br>`hexm/client/gui/controller/back/back_welcome_index.pyc:443` |
| B | `afk_day_to_point` | `bin_table` | `int` | 8 | 直接 | `hexm/client/service/back/back_service.pyc:146`<br>`hexm/common/property_define/avatar/afk_player.pyc:56,66` |
| B | `afk_points` | `bin_table` | `int` | 10 | 直接 | `hexm/client/service/back/back_service.pyc:107,117,124,126,171,222`<br>`hexm/common/property_define/avatar/afk_player.pyc:58,86,88` |
| B | `common_cost_play` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity_new/component/common_cost/common_cost.pyc:19`<br>`hexm/common/common_cost_handler.pyc:23`<br>`hexm/client/gui/controller/shujia/dashuizhang_shuiche.pyc:120` |
| B | `guider_activity_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/grow_up/grow_up_jhzl.pyc:250` |
| B | `jifen_reward` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/battle_moba/battle_moba_reward_show.pyc:80` |
| B | `keju_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/consts/keju_consts.pyc:5`<br>`hexm/client/service/keju/keju_dishi_handler.pyc:35,66,67,80,90,97,98,112,113,114,140,163,182,186,211,325,326,335,336,345,376`<br>`hexm/client/service/keju/keju_renshi_handler.pyc:23,40`<br>`hexm/client/service/keju/keju_service.pyc:80,105,292,296,300,325`<br>`hexm/client/service/keju/keju_tianshi_handler.pyc:51,68,69,70,96,151,180,188,231,232,233,262,270,279,296,313,371,377,394,408,431,441,444,446,450,453,455`<br>`hexm/client/gui/controller/function_panel/activity_keju_handler.pyc:64,65`<br>`hexm/client/gui/controller/keju/chushi_panel.pyc:245`<br>`hexm/client/gui/controller/keju/dishi_panel_new.pyc:70`<br>`hexm/client/gui/controller/keju/renshi_panel.pyc:37`<br>`hexm/client/gui/controller/keju/zhongshi_over_panel.pyc:186,187`<br>`hexm/client/gui/controller/keju/zhongshi_panel.pyc:104,105,107,114,227,231`<br>`hexm/client/gui/controller/mini_task_panel/mini_task_util.pyc:257`<br>`hexm/client/gui/controller/mini_task_panel/ui_component/keju.pyc:92,93,138`<br>`hexm/client/gui/controller/mini_task_panel/ui_handler/click_handler/keju.pyc:47,48,63,83,84` |
| B | `keju_point` | `bin_table` | `int` | 10 | 直接 | `hexm/client/service/keju/keju_dishi_handler.pyc:344,353,361`<br>`hexm/common/property_define/avatar/keju.pyc:24`<br>`hexm/client/gui/controller/mini_task_panel/ui_component/keju.pyc:132,133` |
| B | `offline_work_reward_back_mode` | `bin_table` | `int` | 6 | 直接 | `hexm/client/gui/controller/offline_work/offline_work_reward_shop.pyc:61` |
| B | `pve_box` | `bin_table` | `int` | 94 | 直接 | `hexm/client/service/aojian/aojian_service.pyc:216,476`<br>`hexm/client/gui/controller/aojian/aojian_task.pyc:865,1246`<br>`hexm/client/gui/controller/aojian/aojian_zhanxun_widget.pyc:173,179,288,381` |
| B | `pve_task` | `bin_table` | `int` | 55 | 直接 | `hexm/client/service/aojian/aojian_service.pyc:212`<br>`hexm/common/consts/pvp_level_const.pyc:79`<br>`hexm/client/gui/controller/aojian/aojian_main.pyc:118`<br>`hexm/client/gui/controller/aojian/aojian_task.pyc:148` |
| B | `resident_afk_conf` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/back/back_service.pyc:1774`<br>`hexm/common/consts/afk_task_consts.pyc:17`<br>`hexm/common/consts/new_back_consts.pyc:60`<br>`hexm/client/gui/controller/back_new/resident/letter.pyc:138,223,308`<br>`hexm/client/gui/controller/back_new/resident/main.pyc:79,95,134,143,152`<br>`hexm/client/gui/controller/back_new/resident/task.pyc:461,488,515`<br>`hexm/client/gui/controller/back_new/resident/version.pyc:107`<br>`hexm/client/gui/controller/bag_new/player_equips.pyc:250,267`<br>`hexm/client/gui/controller/peer_information/peer_equip_info.pyc:1032,1049` |
| B | `resident_finish_condition` | `bin_table` | `int` | 39 | 直接 | `hexm/common/consts/afk_task_consts.pyc:27` |
| B | `resident_task_sysd` | `bin_table` | `int` | 30 | 直接 | `hexm/client/service/back/back_service.pyc:1737`<br>`hexm/common/consts/afk_task_consts.pyc:21`<br>`hexm/client/gui/controller/back_new/resident/letter.pyc:299`<br>`hexm/client/gui/controller/back_new/resident/task.pyc:227,403,428` |
| B | `yueli_pursue_common` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/identity/identity_property_new.pyc:322` |

</details>

<details>
<summary>背包、合成与交易（51）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `npcshop_no_index` | `bin_table` | `int` | 5180 | 直接 | `hexm/common/misc.pyc:306` |
| A | `npcshop_stuffs` | `bin_table` | `int` | 5180 | 直接 | `hexm/client/service/sale/npcshop_service.pyc:365,366`<br>`hexm/client/gui/controller/cloth_new/jewelry_box/jewelry_buy.pyc:95,96` |
| A | `npcshop_type_items` | `bin_table` | `int` | 499 | 直接 | `hexm/client/service/sale/npcshop_service.pyc:57,337,537`<br>`hexm/common/misc.pyc:311`<br>`hexm/client/gui/controller/equip_artifact/artifact_daily_shop.pyc:262`<br>`hexm/client/gui/controller/mingge/character_hero_store.pyc:697`<br>`hexm/client/gui/controller/persona_draw_card/persona_drawcard_main.pyc:3313`<br>`hexm/client/gui/controller/shop/npc_shop/npc_shop.pyc:1031` |
| A | `sale_pub_purchase_misc` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/sale/sale_service_base.pyc:570`<br>`hexm/client/gui/controller/shop/market/market_qiugou_sell_detail.pyc:47`<br>`hexm/client/gui/controller/shop/peddler_shop/peddler_qiugou_sell_detail.pyc:66`<br>`hexm/client/gui/controller/shop/shop_qiugou_base.pyc:206` |
| B | `collection_shop_items` | `bin_table` | `int` | 1 | 直接 | `hexm/common/property_define/avatar/collection_shop.pyc:24,33` |
| B | `collection_stuffs_multi` | `bin_table` | `str` | 1 | 直接 | `hexm/client/service/mining/mining.pyc:392` |
| B | `com_composing_table` | `bin_table` | `int` | 68 | 直接 | `hexm/client/manager/interact_compose_manager.pyc:102`<br>`hexm/common/property_define/avatar/stuffs.pyc:734`<br>`hexm/client/gui/controller/compose/compose_free_handler_common.pyc:37`<br>`hexm/client/gui/controller/delivery/delivery_sell.pyc:88`<br>`hexm/client/gui/controller/interact_compose/interact_compose_controller.pyc:67`<br>`hexm/client/gui/controller/interact_compose/interact_compose_for_formula.pyc:472,845`<br>`hexm/client/gui/controller/life_skills/life_skills_combine_dzt.pyc:239`<br>`hexm/client/gui/controller/life_skills/life_skills_combine_float.pyc:377,437`<br>`hexm/client/gui/controller/life_skills/life_skills_util.pyc:48`<br>`hexm/client/gui/controller/small_map/area_map_lifeskill_search.pyc:137,165,247`<br>`hexm/client/gui/controller/small_map/interact_util.pyc:42` |
| B | `com_formula` | `bin_table` | `int` | 1005 | 直接 | `hexm/client/manager/interact_compose_manager.pyc:202,428,433`<br>`hexm/client/service/interact_com/interact_com_service.pyc:893`<br>`hexm/common/datam_misc.pyc:147`<br>`hexm/client/gui/controller/bag/float_ui_manager.pyc:1311`<br>`hexm/client/gui/controller/bag_new/bag_batch_operate/bag_batch_type.pyc:1401`<br>`hexm/client/gui/controller/bag_new/recipe_batch_use_float.pyc:225`<br>`hexm/client/gui/controller/bag_new/stuff_func.pyc:628`<br>`hexm/client/gui/controller/bag_new/stuff_info_float.pyc:2483`<br>`hexm/client/gui/controller/interact_compose/censer_compose/interact_censer_compose_for_formula.pyc:340,348,374,390,399,520,537,551,596,623,653`<br>`hexm/client/gui/controller/interact_compose/censer_compose/interact_censer_compose_for_tj.pyc:92,199,233`<br>`hexm/client/gui/controller/interact_compose/censer_compose/interact_censer_item_detail.pyc:57`<br>`hexm/client/gui/controller/interact_compose/formula_detail.pyc:41`<br>`hexm/client/gui/controller/interact_compose/interact_compose_const.pyc:21`<br>`hexm/client/gui/controller/interact_compose/interact_compose_for_formula.pyc:446,524,540,549,616,664,688,709,730,740,783,809,869`<br>`hexm/client/gui/controller/interact_compose/interact_formula.pyc:80,85,102`<br>`hexm/client/gui/controller/life_skills/life_skills_combine_float.pyc:191`<br>`hexm/client/gui/controller/life_skills/life_skills_controller_ui/life_skills_compose_content_handler.pyc:61,81,82,110,203`<br>`hexm/client/gui/controller/life_skills/life_skills_controller_ui/life_skills_not_learn_ui.pyc:167`<br>`hexm/client/gui/controller/life_skills/life_skills_cook_menu.pyc:57`<br>`hexm/client/gui/controller/life_skills/life_skills_util.pyc:64,131,132` |
| B | `com_formula_auto_learn` | `pyc_only` | `int` | 1 | 直接 | `hexm/client/gui/controller/interact_compose/interact_compose_const.pyc:35` |
| B | `composing_item_vs_component_mapping` | `bin_table` | `str` | 78 | 直接 | `hexm/client/gui/controller/life_skills/life_skills_combine_dzt.pyc:183`<br>`hexm/client/gui/controller/life_skills/life_skills_controller_ui/life_skills_bottom_ui.pyc:171`<br>`hexm/client/gui/controller/life_skills/life_skills_util.pyc:145`<br>`hexm/client/gui/controller/small_map/area_map_lifeskill_search.pyc:481`<br>`hexm/client/gui/controller/small_map/interact_util.pyc:13` |
| B | `coupon_id2stuff` | `bin_table` | `int` | 6 | 直接 | `hexm/client/gui/controller/perk/welfare_newperson_fund_util.pyc:262` |
| B | `daibi_exchange_data` | `bin_table` | `int` | 55 | 直接 | `hexm/client/service/charge/fund_service.pyc:1307`<br>`hexm/client/service/sale/npcshop_service.pyc:515`<br>`hexm/client/util/util.pyc:260`<br>`hexm/client/gui/consts/const.pyc:7962`<br>`hexm/client/gui/controller/bag/daibi_exchange_float.pyc:290,299,308,589,734,835`<br>`hexm/client/gui/controller/business_new/business_main.pyc:227`<br>`hexm/client/gui/controller/charge/charge_main_new.pyc:1157`<br>`hexm/client/gui/controller/common/back_top.pyc:406,416`<br>`hexm/client/gui/controller/daibi_exchange/dai_exchange_types.pyc:175,263,281`<br>`hexm/client/gui/controller/daibi_exchange/daibi_exchange_main.pyc:224,274`<br>`hexm/client/gui/controller/dfzj/dfzj_entrance.pyc:238`<br>`hexm/client/gui/controller/icon_new/stuff_icon.pyc:690`<br>`hexm/client/gui/controller/identity_advanced/haoxia/haoxia_main.pyc:146`<br>`hexm/client/gui/controller/identity_advanced/identity_advanced_main.pyc:504,512`<br>`hexm/client/gui/controller/identity_new_life/identity_new_shop.pyc:195`<br>`hexm/client/gui/controller/mentor_new/mentor_main_page.pyc:414,421`<br>`hexm/client/gui/controller/persona_draw_card/persona_drawcard_main.pyc:2858`<br>`hexm/client/gui/controller/search_tomb/tomb_develop/rob_tomb_develop_main.pyc:248`<br>`hexm/client/gui/controller/secret_book/secret_book_view.pyc:90`<br>`hexm/client/gui/controller/shop/npc_shop/common_npc_shop.pyc:1183,1192`<br>`hexm/client/gui/controller/tianjige/tianjige_points_info_float.pyc:83` |
| B | `daibi_exchange_npc` | `bin_table` | `int` | 27 | 直接 | `hexm/client/gui/controller/common/task_dialog.pyc:1228` |
| B | `effect_change_stuff` | `bin_table` | `int` | 23 | 直接 | `hexm/client/gui/controller/cloth_new/cloth_stuff.pyc:157,164`<br>`hexm/client/gui/controller/cloth_new/cloth_utility.pyc:867,873,2759`<br>`hexm/client/gui/controller/cloth_new/cloth_utility_red_point.pyc:39,50`<br>`hexm/client/gui/controller/clothes3/cloth_util.pyc:843`<br>`hexm/client/gui/controller/clothes3/texiao_content_handler.pyc:396,442` |
| B | `email_send_equips` | `bin_table` | `int` | 4 | 直接 | `hexm/client/gui/controller/email/send_present_float.pyc:346` |
| B | `email_send_stuffs` | `bin_table` | `int` | 12 | 直接 | `hexm/client/gui/controller/email/send_present_float.pyc:346` |
| B | `formula_id_vs_item_mapping` | `bin_table` | `int` | 373 | 直接 | `hexm/client/gui/controller/interact_compose/censer_compose/interact_censer_compose_for_formula.pyc:204`<br>`hexm/client/gui/controller/interact_compose/interact_compose_for_formula.pyc:254,698` |
| B | `gadget_no2stuff` | `bin_table` | `int` | 743 | 直接 | `hexm/common/property_define/avatar/gadget_stuffs.pyc:75` |
| B | `gift_bag` | `bin_table` | `int` | 12 | 直接 | `hexm/common/reward_pack/reward_misc.pyc:17`<br>`hexm/client/manager/npc_talk.pyc:503`<br>`hexm/client/service/benefit/benefit_service.pyc:31`<br>`hexm/common/property_define/avatar/benefit.pyc:29,48`<br>`hexm/client/gui/controller/perk/gift_level.pyc:147,163` |
| B | `gift_stuffs` | `bin_table` | `str` | 3 | 直接 | `hexm/client/gui/controller/send_gift/send_gift_page.pyc:456` |
| B | `mapping_from_item_to_requirment_info` | `bin_table` | `int` | 89 | 直接 | `hexm/client/gui/controller/common/common_send_guis/const_and_util.pyc:33,45,80` |
| B | `mapping_from_item_to_sending_info` | `bin_table` | `int` | 89 | 直接 | `hexm/client/gui/controller/common/common_send_guis/const_and_util.pyc:58,70,110`<br>`hexm/client/gui/controller/send_gift/send_gift_page.pyc:473` |
| B | `mark_stuffs` | `bin_table` | `int` | 3 | 直接 | `hexm/common/misc.pyc:106`<br>`hexm/common/property_define/avatar/mark_stuffs.pyc:22` |
| B | `market_search_items` | `pyc_only` | `str` | 828 | 直接 | `hexm/client/service/sale/sale_search_service.pyc:45,85` |
| B | `money_recycle_conf2` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/daibi_exchange/daibi_exchange_main.pyc:443,455`<br>`hexm/client/gui/controller/mingge/character_hero_store.pyc:863,876`<br>`hexm/client/gui/controller/shop/npc_shop/npc_shop.pyc:1247,1275`<br>`hexm/client/gui/controller/shop/npc_shop/npc_shop_new1.pyc:1142,1161` |
| B | `npcshop_parent_types` | `bin_table` | `int` | 355 | 直接 | `hexm/client/service/sale/npcshop_service.pyc:38,85,133,525`<br>`hexm/client/gui/controller/back_new/back_new_shop.pyc:703,743,851,983,1007`<br>`hexm/client/gui/controller/mingge/character_hero_store.pyc:612,630`<br>`hexm/client/gui/controller/shop/common_exchange_stuff_shop.pyc:596`<br>`hexm/client/gui/controller/shop/npc_shop/common_npc_shop.pyc:1062`<br>`hexm/client/gui/controller/shop/npc_shop/npc_secretbook_shop.pyc:64`<br>`hexm/client/gui/controller/shop/npc_shop/npc_shop.pyc:866,888,950,1007,1241,1274`<br>`hexm/client/gui/controller/shop/npc_shop/npc_shop_new1.pyc:811,837,1214,1235` |
| B | `npcshop_sub_types` | `bin_table` | `int` | 508 | 直接 | `hexm/client/service/sale/npcshop_service.pyc:103,119,199,211,413,519`<br>`hexm/client/gui/controller/daibi_exchange/daibi_exchange_main.pyc:238`<br>`hexm/client/gui/controller/floating_life_in_town/floating_life_in_town_main.pyc:101`<br>`hexm/client/gui/controller/perk/welfare_fund_main.pyc:525`<br>`hexm/client/gui/controller/perk/welfare_monthly_fund.pyc:346`<br>`hexm/client/gui/controller/shop/npc_shop/common_npc_shop.pyc:861,976,1063,1160,1223`<br>`hexm/client/gui/controller/shop/npc_shop/npc_shop.pyc:715,1008` |
| B | `npcshop_type_other_info` | `bin_table` | `int` | 508 | 直接 | `hexm/client/service/sale/npcshop_service.pyc:340,381`<br>`hexm/client/gui/controller/mingge/character_hero_store.pyc:700` |
| B | `peddler_search_items` | `pyc_only` | `str` | 2531 | 直接 | `hexm/client/service/sale/sale_search_service.pyc:34,74` |
| B | `present_config` | `bin_table` | `int` | 11 | 直接 | `hexm/client/service/friend/friend_service.pyc:1482,1497`<br>`hexm/client/service/present/present_service.pyc:39`<br>`hexm/common/property_define/avatar/present.pyc:108`<br>`hexm/client/gui/controller/email/send_present_float.pyc:103,114`<br>`hexm/client/gui/controller/send_gift/email_gift_page.pyc:212,249`<br>`hexm/client/gui/controller/send_gift/send_gift_email.pyc:155,212,227` |
| B | `present_receive_score` | `bin_table` | `int` | 1 | 直接 | `hexm/common/property_define/avatar/present.pyc:42` |
| B | `present_type_config` | `bin_table` | `int` | 3 | 直接 | `hexm/client/service/present/present_service.pyc:33`<br>`hexm/common/property_define/avatar/present.pyc:113`<br>`hexm/client/gui/controller/email/email_send.pyc:580,583,612` |
| B | `present_types` | `bin_table` | `int` | 3 | 直接 | `hexm/client/gui/controller/email/send_present_float.pyc:231,232,367` |
| B | `recipe_to_stuff_no` | `bin_table` | `int` | 373 | 直接 | `hexm/client/gui/controller/life_skills/life_skills_combine_float.pyc:233` |
| B | `recycle_stuff_items` | `bin_table` | `int` | 868 | 直接 | `hexm/client/gui/controller/bag_new/bag_batch_operate/bag_auto_recycle_float.pyc:281`<br>`hexm/client/gui/controller/bag_new/stuff_info_float.pyc:2024,2025`<br>`hexm/client/gui/handler/reward.pyc:471,506,814,852` |
| B | `recycle_stuff_items_condition` | `bin_table` | `int` | 10 | 直接 | `hexm/client/gui/controller/bag_new/bag_batch_operate/bag_auto_recycle_float.pyc:34,37` |
| B | `recycle_stuff_items_type` | `bin_table` | `str` | 22 | 直接 | `hexm/client/gui/controller/bag_new/bag_batch_operate/bag_auto_recycle_float.pyc:279` |
| B | `shop_buy_sell_delay` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/equip_artifact/artifact_auction_shop/artifact_auction_buy_detial.pyc:73`<br>`hexm/client/gui/controller/shop/peddler_shop/peddler_buy_detail_new.pyc:180`<br>`hexm/client/gui/controller/shop/peddler_shop/peddler_sell_detail.pyc:213`<br>`hexm/client/gui/controller/shop/peddler_shop/peddler_sell_detail_new.pyc:365` |
| B | `shopping_cart_cheap_gift` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/daily_buy/daily_buy_main.pyc:532,916` |
| B | `stall_items` | `bin_table` | `int` | 313 | 直接 | `hexm/common/datam_misc.pyc:469`<br>`hexm/client/gui/controller/delivery/delivery_sell.pyc:155` |
| B | `stall_type_info` | `bin_table` | `int` | 3 | 直接 | `hexm/client/entity_new/component/interactcom/interact_stall.pyc:115`<br>`hexm/client/service/delivery/delivery_service.pyc:1117,1179,1235`<br>`hexm/common/consts/sale_consts.pyc:153,168`<br>`hexm/common/property_define/avatar/sale.pyc:381`<br>`hexm/client/gui/controller/delivery/delivery_peddler.pyc:97`<br>`hexm/client/gui/controller/delivery/delivery_sell.pyc:80,87`<br>`hexm/client/gui/controller/delivery/delivery_shop_page.pyc:825`<br>`hexm/client/gui/controller/delivery/delivery_stall_main.pyc:312`<br>`hexm/client/gui/controller/delivery/delivery_stall_rank_main.pyc:189`<br>`hexm/client/gui/controller/interaction/interact_com.pyc:3670,3698` |
| B | `stuff_exchange_money` | `pyc_only` | `tuple` | 200 | 直接 | `hexm/client/gui/controller/shop/common_exchange_stuff_shop.pyc:94,727,759` |
| B | `stuff_exchange_shop_type` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/shop/common_exchange_stuff_shop.pyc:735,807` |
| B | `stuff_item_request_config` | `bin_table` | `int` | 10 | 直接 | `hexm/client/gui/controller/common/common_send_guis/const_and_util.pyc:36` |
| B | `stuff_item_send_config` | `bin_table` | `int` | 10 | 直接 | `hexm/client/gui/controller/common/common_send_guis/const_and_util.pyc:61` |
| B | `stuff_star_rule` | `bin_table` | `int` | 3 | 直接 | `hexm/client/manager/stuff_rule_manager.pyc:15` |
| B | `tlshop_exchange_data` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/shop/time_limit_shop_new/time_limit_shop_exchange.pyc:238,351` |
| B | `tlshop_reward_stage` | `bin_table` | `int` | 5 | 直接 | `hexm/client/service/sale/time_limit_shop_service.pyc:180,188`<br>`hexm/client/gui/controller/shop/time_limit_shop_new/time_limit_shop_rebate.pyc:100,156` |
| B | `tlshop_settings` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/sale/time_limit_shop_service.pyc:164`<br>`hexm/client/gui/controller/shop/time_limit_shop_new/time_limit_shop_exchange.pyc:335`<br>`hexm/client/gui/controller/shop/time_limit_shop_new/time_limit_shop_main_page.pyc:222,288,321` |
| B | `top_limit` | `bin_table` | `int` | 53 | 直接 | `hexm/common/consts/money_consts.pyc:303,322`<br>`hexm/common/property_define/avatar/money_limit.pyc:53`<br>`hexm/client/gui/controller/back_new/activity_list.pyc:508`<br>`hexm/client/gui/controller/back_new/back_new_shop.pyc:754,759`<br>`hexm/client/gui/controller/back_new/back_tasks.pyc:893`<br>`hexm/client/gui/controller/bag/daibi_exchange_float.pyc:534,535,616,617`<br>`hexm/client/gui/controller/identity/identity_property_new.pyc:305,306`<br>`hexm/client/gui/controller/identity_new_life/identity_new_peiyuan.pyc:117,118` |
| B | `view_exchange_data` | `bin_table` | `int` | 121 | 直接 | `hexm/client/manager/children_entrance_manager.pyc:68`<br>`hexm/client/service/token_progress/token_progress_service.pyc:102,108,114`<br>`hexm/client/gui/controller/token/token_progress_float.pyc:330`<br>`hexm/client/gui/controller/token/token_progress_main.pyc:537` |

</details>

<details>
<summary>行当、行商与生活（33）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `life_suit_unlock_cost` | `bin_table` | `int` | 6 | 直接 | `hexm/client/gui/controller/bag_new/life_equip_panel.pyc:260` |
| B | `business_life_cultivate_level` | `bin_table` | `int` | 21 | 映射 | `hexm/client/gui/controller/identity/identity_main_new.pyc:36`<br>`hexm/client/gui/controller/identity/identity_produce_new.pyc:230` |
| B | `chivalrous_data` | `bin_table` | `int` | 3 | 直接 | `hexm/common/property_define/avatar/chivalrous.pyc:30,31,67`<br>`hexm/client/gui/controller/bag/daibi_exchange_float.pyc:596` |
| B | `collect_accelerate_conf` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/interact_com/interact_com_service.pyc:385`<br>`hexm/client/gui/controller/identity_new/collect/identity_new_collect.pyc:41` |
| B | `collection_tools` | `bin_table` | `str` | 20 | 直接 | `hexm/common/data_cache_common.pyc:97`<br>`hexm/client/gui/controller/interaction/interact_com.pyc:4720` |
| B | `courier_data` | `bin_table` | `int` | 18 | 直接 | `hexm/client/service/ss_flower_market/express_npc_manager.pyc:373,374,436,457`<br>`hexm/client/service/ss_flower_market/ss_flower_market_service.pyc:240,278,281,383,565,567,587,614,623,640,643`<br>`hexm/common/property_define/avatar/express_flower.pyc:91`<br>`hexm/client/gui/controller/interaction/interact_com.pyc:2000`<br>`hexm/client/gui/controller_new/controller_parts/ss_flower_market/ss_flower_item_choose.pyc:206`<br>`hexm/client/gui/controller_new/controller_parts/ss_flower_market/ss_npc_detail.pyc:117`<br>`hexm/client/gui/controller_new/controller_parts/ss_flower_market/ss_record_comment.pyc:66`<br>`hexm/client/gui/controller_new/controller_parts/ss_flower_market/ss_send_gift.pyc:76,89,153` |
| B | `craftsman_life_cultivate_level` | `bin_table` | `int` | 21 | 映射 | `hexm/client/gui/controller/identity/identity_main_new.pyc:37`<br>`hexm/client/gui/controller/identity/identity_produce_new.pyc:230` |
| B | `identity_attr_atk_sf` | `bin_table` | `int` | 40 | 映射 | `hexm/client/gui/controller/identity/identity_property_new.pyc:35,55` |
| B | `identity_attr_base` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/identity/identity_property_new.pyc:56` |
| B | `identity_attr_cri_re_sf` | `bin_table` | `int` | 40 | 映射 | `hexm/client/gui/controller/identity/identity_property_new.pyc:32,55` |
| B | `identity_attr_cri_sf` | `bin_table` | `int` | 40 | 映射 | `hexm/client/gui/controller/identity/identity_property_new.pyc:33,55` |
| B | `identity_attr_hit_re_sf` | `bin_table` | `int` | 40 | 映射 | `hexm/client/gui/controller/identity/identity_property_new.pyc:36,55` |
| B | `identity_attr_hit_sf` | `bin_table` | `int` | 40 | 映射 | `hexm/client/gui/controller/identity/identity_property_new.pyc:38,55` |
| B | `identity_attr_hp_max_sf` | `bin_table` | `int` | 40 | 映射 | `hexm/client/gui/controller/identity/identity_property_new.pyc:34,55` |
| B | `identity_attr_m_def_sf` | `bin_table` | `int` | 40 | 映射 | `hexm/client/gui/controller/identity/identity_property_new.pyc:37,55` |
| B | `identity_attr_p_def_sf` | `bin_table` | `int` | 40 | 映射 | `hexm/client/gui/controller/identity/identity_property_new.pyc:39,55` |
| B | `identity_choose` | `bin_table` | `int` | 5 | 直接 | `hexm/client/service/guild/guild_service.pyc:1161`<br>`hexm/client/service/identity/identity_service.pyc:500`<br>`hexm/client/gui/controller/common/pc_common_use/pc_assassination_fight.pyc:23`<br>`hexm/client/gui/controller/guild/guild_apply_limit.pyc:109,254`<br>`hexm/client/gui/controller/guild/guild_introduction_item.pyc:159,165`<br>`hexm/client/gui/controller/identity/identity_main_new.pyc:116,333,354`<br>`hexm/client/gui/controller/identity/identity_produce_collapse_panel.pyc:36`<br>`hexm/client/gui/controller/identity/identity_produce_new.pyc:248`<br>`hexm/client/gui/controller/identity/identity_raise_panel.pyc:348`<br>`hexm/client/gui/controller/identity_new_life/identity_new_juehuo.pyc:121`<br>`hexm/client/gui/controller/interaction/interact_icon.pyc:400`<br>`hexm/client/gui/controller/mentor/mentor_share_popup.pyc:157`<br>`hexm/client/gui/controller/team/target_level_select.pyc:928`<br>`hexm/client/gui/controller/team/team_list.pyc:2062`<br>`hexm/client/gui/controller/team/team_task_target_choose.pyc:382`<br>`hexm/client/gui/handler/identity_handler.pyc:90,99` |
| B | `identity_choose_percent` | `bin_table` | `int` | 4 | 直接 | `hexm/client/gui/controller/identity/identity_main_new.pyc:168,177` |
| B | `identity_clear` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/identity/identity_service.pyc:157`<br>`hexm/client/gui/controller/identity/identity_common.pyc:33,49`<br>`hexm/client/gui/controller/identity/identity_grow_new.pyc:771`<br>`hexm/client/gui/controller/identity/identity_property_new.pyc:425`<br>`hexm/client/gui/controller/identity/identity_raise_new.pyc:74` |
| B | `jail_data` | `bin_table` | `int` | 1 | 直接 | `hexm/client/manager/npc_func.pyc:870`<br>`hexm/client/manager/npc_manager.pyc:79`<br>`hexm/client/service/main_player/main_player.pyc:419,1155,1157`<br>`hexm/client/service/xiayi/xiayi_service.pyc:235`<br>`hexm/common/property_define/avatar/jail.pyc:49,51,53,55`<br>`hexm/client/gui/controller/business/business_buy.pyc:356`<br>`hexm/client/gui/controller/loading/jail_loading.pyc:68,125`<br>`hexm/client/gui/controller/mingge/character_main.pyc:1210`<br>`hexm/client/gui/controller/prison/bail_from_prison.pyc:95`<br>`hexm/client/gui/controller/prison/in_prison_left_time.pyc:50`<br>`hexm/client/gui/controller/prison/prison_evil.pyc:40`<br>`hexm/client/gui/controller/prison/submit_pardon.pyc:34,70,107`<br>`hexm/client/gui/controller/task_answer/normal_answer_panel_new.pyc:503,509` |
| B | `jail_data_gameplay` | `bin_table` | `int` | 1 | 直接 | `hexm/client/manager/npc_talk.pyc:403` |
| B | `jail_red_kill_base` | `bin_table` | `int` | 1 | 直接 | `hexm/common/property_define/avatar/jail.pyc:91` |
| B | `jieyu_data` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/jieyu/jieyu_service.pyc:40,53,56,96,136,141,143,209,216,218,224,241,271,273,284,285,289,293,304,312,320,334,337,358,403,408`<br>`hexm/client/service/zhuxian_jieyu/zhuxian_jieyu_service.pyc:72,99,142`<br>`hexm/client/gui/controller/chat/new_talk_popo/content_handler/content_component/jail.pyc:42,44,46`<br>`hexm/client/gui/controller/dungeon/dungeon_large_scale_enter_apply.pyc:715`<br>`hexm/client/gui/controller/mini_task_panel/ui_handler/desc_handler/rescue_key.pyc:36`<br>`hexm/client/gui/controller/mini_task_panel/ui_handler/title_handler/rescue_key.pyc:43`<br>`hexm/client/gui/controller/prison/prison_help_select.pyc:72,186`<br>`hexm/client/gui/controller/rescue/npc_rescue_options.pyc:19`<br>`hexm/client/gui/controller/rescue/rescue_select.pyc:50`<br>`hexm/client/gui/handler/rescue_handler.pyc:63` |
| B | `life_attr_temp_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity_new/component/life/life_attr.pyc:42`<br>`hexm/client/service/attr/attr_service.pyc:100,104`<br>`hexm/client/service/weather/weather_service.pyc:236`<br>`hexm/client/gui/controller/small_map/weather_widget.pyc:128,171,173,175,177` |
| B | `offline_work_place_data` | `bin_table` | `int` | 5 | 直接 | `hexm/client/gui/controller/offline_work/component/offline_work_collect_stamp_scrollview.pyc:59` |
| B | `offline_work_shishe` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/offline_work/offline_work_shishe.pyc:28,29,64` |
| B | `online_begging_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity_new/component/state/state_begging.pyc:54`<br>`hexm/client/entity_new/component/sync/player_other/sync_begging.pyc:14`<br>`hexm/client/service/online_work/online_work_service.pyc:35,75,333,348,350,407`<br>`hexm/client/gui/controller/offline_work/offline_work_shishe.pyc:183`<br>`hexm/client/gui/controller/online_begging/online_begging_main.pyc:42` |
| B | `online_begging_events` | `bin_table` | `int` | 6 | 直接 | `hexm/client/gui/controller/online_begging/online_begging_diary_popup.pyc:50`<br>`hexm/client/gui/controller/online_begging/online_begging_main.pyc:308` |
| B | `online_begging_kidnap_event` | `bin_table` | `int` | 3 | 直接 | `hexm/client/service/online_work/online_work_service.pyc:165,176,180,182,190` |
| B | `painter_life_cultivate_level` | `bin_table` | `int` | 21 | 映射 | `hexm/client/gui/controller/identity/identity_main_new.pyc:38`<br>`hexm/client/gui/controller/identity/identity_produce_new.pyc:230` |
| B | `paoshang_price_base` | `bin_table` | `str` | 900 | 直接 | `hexm/client/gui/controller/business/business_buy.pyc:559` |
| B | `police_life_cultivate_level` | `bin_table` | `int` | 21 | 映射 | `hexm/client/gui/controller/identity/identity_main_new.pyc:35`<br>`hexm/client/gui/controller/identity/identity_produce_new.pyc:230` |
| B | `wanted_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/wanted/wanted_service.pyc:28` |

</details>

<details>
<summary>场景、移动与交互（25）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| B | `boat_road` | `bin_table` | `int` | 10 | 直接 | `hexm/client/service/interact_com/interact_com_service.pyc:1668` |
| B | `com_change` | `bin_table` | `str` | 1686 | 直接 | `hexm/client/entity/interact_com/interact_com_entity.pyc:1828`<br>`hexm/client/manager/entity_distance_detection/interact_com_distance_manager.pyc:406`<br>`hexm/client/service/interact_com/interact_com_service.pyc:637,643,651,654,680,683,1686`<br>`hexm/client/service/multi_rob_tomb/multi_rob_progress_handler.pyc:581`<br>`hexm/client/service/southsea_detective/southsea_detective_service.pyc:440`<br>`hexm/client/gui/controller/interaction/handler/interact_handler.pyc:114,475,735`<br>`hexm/client/gui/controller/interaction/interact_com.pyc:2108,2122,4359`<br>`hexm/client/gui/controller/interaction/interact_snowman.pyc:484`<br>`hexm/client/gui/controller/multi_rob_tomb/multi_rob_speical_skill.pyc:204` |
| B | `com_passive` | `bin_table` | `int` | 213 | 直接 | `hexm/client/gui/controller/interaction/interact_snowman.pyc:493` |
| B | `com_player_change` | `bin_table` | `str` | 96 | 直接 | `hexm/client/service/interact_com/interact_com_service.pyc:1912`<br>`hexm/client/gui/controller/interaction/interact_com.pyc:2582,3324,3497` |
| B | `com_player_state` | `bin_table` | `str` | 179 | 直接 | `hexm/client/entity_new/component/interactcom/interactcom.pyc:411`<br>`hexm/client/entity_new/component/interactcom/interactcom_attach.pyc:119`<br>`hexm/client/service/interact_com/interact_com_service.pyc:1962`<br>`hexm/client/service/npc_swing/npc_swing_service.pyc:96`<br>`hexm/client/gui/controller/interaction/interact_com.pyc:3401` |
| B | `connected_spaces` | `pyc_only` | `int` | 42 | 直接 | `hexm/client/service/yabiao/yabiao_service.pyc:379` |
| B | `expression_action_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/expression_action_edit/face_expression_service.pyc:161,394,405,558`<br>`hexm/client/gui/controller/expression_action/expression_action_record.pyc:90,370,532`<br>`hexm/client/gui/controller/expression_action/expression_action_record_state.pyc:428`<br>`hexm/client/gui/controller/expression_action/expression_edit.pyc:53,117,169`<br>`hexm/client/gui/controller/expression_action/expression_edit_utility.pyc:143,166,191` |
| B | `expression_action_parameter` | `bin_table` | `int` | 51 | 直接 | `hexm/client/service/expression_action_edit/face_expression_service.pyc:173` |
| B | `fyzb_param` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity_new/component/state/state_fyzb.pyc:159,174,194,208`<br>`hexm/client/service/jump/jump_service.pyc:149,411,469,555,571,604`<br>`hexm/client/service/skills/skill_service.pyc:1196`<br>`hexm/common/property_define/avatar/jump.pyc:58` |
| B | `init_interact_com_priority` | `bin_table` | `str` | 1 | 直接 | `hexm/client/manager/entity_distance_detection/interact_com_distance_manager.pyc:168,169` |
| B | `interact_buff_visible_map` | `bin_table` | `str` | 2 | 直接 | `hexm/client/service/buff/buff_service.pyc:112` |
| B | `isolation_scene` | `bin_table` | `int` | 3 | 直接 | `hexm/client/world/worldm.pyc:2297` |
| B | `jump_follow_config` | `bin_table` | `int` | 4 | 直接 | `hexm/client/entity_new/component/sync/common/sync_jump_follow.pyc:272` |
| B | `life_weapon_interact` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity_new/component/life/life_weapon.pyc:64,149,235`<br>`hexm/client/gui/controller/interaction/interact_com.pyc:2912` |
| B | `ride_add_interact_conf` | `bin_table` | `int` | 2 | 直接 | `hexm/common/property_define/other_avatar/mount_interact.pyc:33` |
| B | `ride_water_interact` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity_new/component/riding/ride_fish.pyc:80`<br>`hexm/client/service/ride_fish/ride_fish_service.pyc:53,134,263,271,276`<br>`hexm/client/gui/controller/ride/ride_fish_distance.pyc:52` |
| B | `saddle_stuffs` | `bin_table` | `int` | 13 | 直接 | `hexm/client/gui/controller/cloth_new/cloth_utility.pyc:858`<br>`hexm/client/gui/controller/cloth_new/cloth_utility_dialog.pyc:119`<br>`hexm/client/gui/controller/clothes3/horse_content_handler.pyc:648` |
| B | `safe_area_guard` | `bin_table` | `int` | 27 | 直接 | `hexm/client/manager/safe_area_manager.pyc:129,155` |
| B | `same_space_trans_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/service/main_player/main_player.pyc:1333` |
| B | `scene_info_all` | `bin_table` | `int` | 1182 | 直接 | `hexm/client/entity/local_entity/attach_entity.pyc:78`<br>`hexm/client/entity_new/component/buff/buff.pyc:2176`<br>`hexm/client/entity_new/local_entity/attach_entity.pyc:80`<br>`hexm/client/service/ss_flower_market/ss_flower_market_service.pyc:115` |
| B | `space_overstep` | `bin_table` | `int` | 174 | 直接 | `hexm/client/manager/world_area_manager.pyc:45,46` |
| B | `swim_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity_new/component/buff/buff.pyc:30`<br>`hexm/client/entity_new/component/sync/player_other/sync_die.pyc:109,110`<br>`hexm/common/property_define/avatar/jump.pyc:443,483,500,505,585` |
| B | `swim_cost` | `bin_table` | `int` | 9 | 直接 | `hexm/common/property_define/avatar/jump.pyc:495` |
| B | `universes_space_type` | `bin_table` | `int` | 283 | 直接 | `hexm/client/gui/controller/dungeon/task_teammate.pyc:501`<br>`hexm/client/gui/controller/task/new_world_task.pyc:268,290` |
| B | `vehicle_data` | `bin_table` | `int` | 8 | 直接 | `hexm/client/entity_new/npc/vehicle_npc.pyc:54,141`<br>`hexm/client/manager/npc_distance_detection/npc_normal_interaction_helper.pyc:147,304`<br>`hexm/client/net/entities/battle_npc.pyc:24`<br>`hexm/client/service/mount/mount_operation_handler.pyc:20,21`<br>`hexm/client/service/mount/mount_service.pyc:529,566,579,594`<br>`hexm/common/consts/multi_mount_consts.pyc:35` |

</details>

<details>
<summary>外观与角色资料（19）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| B | `avatar_birth` | `bin_table` | `int` | 1 | 直接 | `hexm/client/camera/camera.pyc:531,539,540`<br>`hexm/common/misc.pyc:3059`<br>`hexm/client/gui/controller/chat/new_talk_popo/content_handler/content_component/go_to.pyc:322` |
| B | `change_body_type_data` | `bin_table` | `int` | 14 | 直接 | `hexm/client/service/school_body_change/body_change.pyc:21`<br>`hexm/client/gui/controller/body_change/body_change.pyc:238,256` |
| B | `cloth_upgrade` | `bin_table` | `int` | 2 | 直接 | `hexm/client/gui/controller/cloth_new/cloth_stuff.pyc:661`<br>`hexm/client/gui/controller/cloth_new/cloth_utility.pyc:933,1162,2322,2338,2344,2345`<br>`hexm/client/gui/controller/cloth_new/cloth_view_dress_right_detail.pyc:233,289`<br>`hexm/client/gui/controller/clothes3/cloth_color.pyc:459,942,2082,2172,2267,2449,2452`<br>`hexm/client/gui/controller/clothes3/cloth_item3.pyc:232`<br>`hexm/client/gui/controller/clothes3/cloth_util.pyc:445`<br>`hexm/client/gui/controller/clothes3/cloth_wenyang.pyc:279`<br>`hexm/client/gui/controller/clothes3/color_plan_choose.pyc:386,403,413`<br>`hexm/client/gui/controller/clothes3/yayun/yayun_collect_book_detail.pyc:487`<br>`hexm/client/gui/controller/clothes3/yayun/yayun_rank_other_showroom.pyc:310`<br>`hexm/client/gui/controller/icon_new/equip_icon.pyc:112`<br>`hexm/client/gui/controller/screenshot_new/screenshot_pendant.pyc:155,184` |
| B | `clothes_collect` | `bin_table` | `int` | 7 | 直接 | `hexm/client/service/clothes_collect/clothes_collect_service.pyc:21`<br>`hexm/client/gui/controller/clothes_collect/clothes_collect_main.pyc:70,259`<br>`hexm/client/gui/controller/clothes_collect/clothes_collect_model_handler.pyc:34`<br>`hexm/client/gui/controller/clothes_collect/huazhao22_clothes_collect_detail.pyc:155`<br>`hexm/client/gui/controller/clothes_collect/huazhao22_clothes_collect_series.pyc:51` |
| B | `clothes_collect_basic` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/clothes_collect/clothes_collect_main.pyc:290` |
| B | `clothes_collect_item` | `bin_table` | `int` | 13 | 直接 | `hexm/client/service/clothes_collect/clothes_collect_service.pyc:31`<br>`hexm/client/gui/controller/clothes_collect/clothes_collect_detail.pyc:182,202`<br>`hexm/client/gui/controller/clothes_collect/clothes_collect_model_item.pyc:47`<br>`hexm/client/gui/controller/clothes_collect/huazhao22_clothes_collect_detail.pyc:145`<br>`hexm/client/gui/controller/clothes_collect/util.pyc:19,182,210,221` |
| B | `clothes_collect_main_reverse_index` | `bin_table` | `int` | 5 | 直接 | `hexm/client/service/clothes_collect/clothes_collect_service.pyc:36` |
| B | `clothes_collect_second_reverse_index` | `bin_table` | `int` | 5 | 直接 | `hexm/client/service/clothes_collect/clothes_collect_service.pyc:41`<br>`hexm/client/gui/controller/clothes_collect/clothes_collect_model_handler.pyc:38`<br>`hexm/client/gui/controller/clothes_collect/huazhao22_clothes_collect_detail.pyc:160`<br>`hexm/client/gui/controller/clothes_collect/huazhao22_clothes_collect_series.pyc:55`<br>`hexm/client/gui/controller/clothes_collect/util.pyc:186` |
| B | `clothes_collect_series` | `bin_table` | `int` | 5 | 直接 | `hexm/client/service/clothes_collect/clothes_collect_service.pyc:26`<br>`hexm/client/gui/controller/clothes_collect/clothes_collect_model_handler.pyc:30`<br>`hexm/client/gui/controller/clothes_collect/clothes_collect_model_item.pyc:43`<br>`hexm/client/gui/controller/clothes_collect/huazhao22_clothes_collect_detail.pyc:150`<br>`hexm/client/gui/controller/clothes_collect/huazhao22_clothes_collect_series.pyc:47`<br>`hexm/client/gui/controller/clothes_collect/util.pyc:184` |
| B | `haircut_stall_param` | `bin_table` | `int` | 1 | 直接 | `hexm/client/entity_new/component/face/face_mixin.pyc:1067` |
| B | `makeup_groups` | `bin_table` | `int` | 6 | 直接 | `hexm/common/combat/makeup_misc.pyc:15` |
| B | `makeup_id2group` | `bin_table` | `int` | 125 | 直接 | `hexm/common/combat/makeup_misc.pyc:35` |
| B | `makeup_mode` | `bin_table` | `int` | 4 | 直接 | `hexm/common/combat/makeup_misc.pyc:45` |
| B | `makeup_school` | `pyc_only` | `tuple` | 32 | 直接 | `hexm/client/entity_new/component/makeup/handlers/makeup_change_model_handler.pyc:49` |
| B | `makeup_unlock_data` | `bin_table` | `int` | 202 | 直接 | `hexm/client/service/face/face_service.pyc:244,992,1078,1087`<br>`hexm/client/gui/controller/cloth_new/cloth_face/face_part_right.pyc:329,375,547,614,626,845,892`<br>`hexm/client/gui/controller/cloth_new/cloth_face_makeup_page.pyc:381`<br>`hexm/client/gui/controller/cloth_new/cloth_face_page.pyc:773`<br>`hexm/client/gui/controller/cloth_new/cloth_stuff.pyc:583`<br>`hexm/client/gui/controller/clothes3/yayun/yayun_rank_other_showroom.pyc:425`<br>`hexm/client/gui/controller/face2/face_change_page.pyc:173`<br>`hexm/client/gui/controller/face2/face_makeup_page.pyc:317`<br>`hexm/client/gui/controller/face2/face_page.pyc:925`<br>`hexm/client/gui/controller/face2/face_part.pyc:1083`<br>`hexm/client/gui/controller/face2/face_part_item.pyc:344,466,520`<br>`hexm/client/gui/controller/peer_information/peer_equip_info.pyc:909` |
| B | `makeup_unlock_items` | `bin_table` | `int` | 15 | 直接 | `hexm/client/manager/logout_manager.pyc:95` |
| B | `name_block` | `bin_table` | `int` | 30 | 直接 | `hexm/client/util/util.pyc:1491`<br>`hexm/client/gui/controller/character/detail_char.pyc:406`<br>`hexm/client/gui/controller/character/history_char.pyc:156`<br>`hexm/client/gui/controller/character_property/change_name.pyc:172`<br>`hexm/client/gui/controller/face/face_login.pyc:192`<br>`hexm/client/gui/controller/face2/face_login.pyc:292`<br>`hexm/client/gui/controller/patch/patch_create_name.pyc:113`<br>`hexm/client/gui/controller/skill/skill_create/skill_create_icon_change_name.pyc:203` |
| B | `nickname_change_config` | `bin_table` | `int` | 1 | 直接 | `hexm/client/gui/controller/character_property/change_name.pyc:80,94` |
| B | `stuff_unlock_makeups` | `bin_table` | `int` | 15 | 直接 | `hexm/client/gui/controller/bag_new/stuff_func.pyc:3319` |

</details>

<details>
<summary>主线场景（112）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `spaces.s4902.event` | `bin_table` | `int` | 18 | 模板 | `hexm/common/space_common.pyc:1095` |
| A | `spaces.s4902.quest` | `bin_table` | `int` | 8 | 模板 | `hexm/common/space_common.pyc:1116` |
| A | `spaces.s4903.event` | `bin_table` | `int` | 15 | 模板 | `hexm/common/space_common.pyc:1095` |
| A | `spaces.s4903.quest` | `bin_table` | `int` | 8 | 模板 | `hexm/common/space_common.pyc:1116` |
| A | `spaces.s19286.monster` | `bin_table` | `int` | 1 | 模板 | `hexm/common/space_common.pyc:1102` |
| B | `spaces.s7.interactPointStuff` | `bin_table` | `int` | 443 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s7.navipoint` | `bin_table` | `int` | 757 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s8.interactPointStuff` | `bin_table` | `int` | 51 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s8.navipoint` | `bin_table` | `int` | 204 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s8.region` | `bin_table` | `int` | 14 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s8.trap` | `bin_table` | `int` | 4 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s10.interactPointStuff` | `bin_table` | `int` | 120 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s10.navipoint` | `bin_table` | `int` | 166 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s10.region` | `bin_table` | `int` | 9 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s10.trap` | `bin_table` | `int` | 18 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s11.interactPointStuff` | `bin_table` | `int` | 172 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s11.navipoint` | `bin_table` | `int` | 71 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s11.region` | `bin_table` | `int` | 13 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s12.interactPointStuff` | `bin_table` | `int` | 33 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s12.navipoint` | `bin_table` | `int` | 177 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s12.region` | `bin_table` | `int` | 13 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s17.interactPointStuff` | `bin_table` | `int` | 136 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s17.navipoint` | `bin_table` | `int` | 227 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s17.region` | `bin_table` | `int` | 11 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s30.interactPointStuff` | `bin_table` | `int` | 17 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s30.navipoint` | `bin_table` | `int` | 1283 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s30.region` | `bin_table` | `int` | 14 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s37.interactPointStuff` | `bin_table` | `int` | 20 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s37.navipoint` | `bin_table` | `int` | 765 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s37.region` | `bin_table` | `int` | 10 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s43.interactPointStuff` | `bin_table` | `int` | 13 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s43.navipoint` | `bin_table` | `int` | 180 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s43.region` | `bin_table` | `int` | 7 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s74.interactPointStuff` | `bin_table` | `int` | 13 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s2731.navipoint` | `bin_table` | `int` | 685 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s4902.interactPointStuff` | `bin_table` | `int` | 38 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s4902.navipoint` | `bin_table` | `int` | 16 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s4903.interactPointStuff` | `bin_table` | `int` | 38 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s4903.navipoint` | `bin_table` | `int` | 16 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s6000.navipoint` | `bin_table` | `int` | 165 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s6000.transportation_npc` | `bin_table` | `int` | 1 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s6000.trap` | `bin_table` | `int` | 3 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s6001.navipoint` | `bin_table` | `int` | 1 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s6001.transportation_npc` | `bin_table` | `int` | 1 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s6001.trap` | `bin_table` | `int` | 3 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s15200.transportation_npc` | `bin_table` | `int` | 1 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s15201.navipoint` | `bin_table` | `int` | 1333 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s15201.region` | `bin_table` | `int` | 19 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s15201.transportation_npc` | `bin_table` | `int` | 1 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s15203.transportation_npc` | `bin_table` | `int` | 1 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s15204.navipoint` | `bin_table` | `int` | 1481 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s15204.region` | `bin_table` | `int` | 19 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s15205.trap` | `bin_table` | `int` | 1 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s15206.interactPointStuff` | `bin_table` | `int` | 195 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s15206.navipoint` | `bin_table` | `int` | 598 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s15206.region` | `bin_table` | `int` | 18 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s15206.transportation_npc` | `bin_table` | `int` | 10 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s15206.trap` | `bin_table` | `int` | 3 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s15207.navipoint` | `bin_table` | `int` | 1481 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s15207.region` | `bin_table` | `int` | 19 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s15207.trap` | `bin_table` | `int` | 1 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s15208.region` | `bin_table` | `int` | 1 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s15208.transportation_npc` | `bin_table` | `int` | 1 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s15209.interactPointStuff` | `bin_table` | `int` | 195 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s15209.navipoint` | `bin_table` | `int` | 598 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s15209.region` | `bin_table` | `int` | 18 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s15209.transportation_npc` | `bin_table` | `int` | 10 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s15209.trap` | `bin_table` | `int` | 3 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s15210.navipoint` | `bin_table` | `int` | 1481 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s15210.region` | `bin_table` | `int` | 19 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s15210.trap` | `bin_table` | `int` | 1 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s15211.interactPointStuff` | `bin_table` | `int` | 195 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s15211.navipoint` | `bin_table` | `int` | 598 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s15211.region` | `bin_table` | `int` | 18 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s15211.transportation_npc` | `bin_table` | `int` | 10 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s15211.trap` | `bin_table` | `int` | 3 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s15212.navipoint` | `bin_table` | `int` | 1481 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s15212.region` | `bin_table` | `int` | 19 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s15212.transportation_npc` | `bin_table` | `int` | 1 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s15213.transportation_npc` | `bin_table` | `int` | 1 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s15214.interactPointStuff` | `bin_table` | `int` | 195 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s15214.navipoint` | `bin_table` | `int` | 598 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s15214.region` | `bin_table` | `int` | 18 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s15214.transportation_npc` | `bin_table` | `int` | 10 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s15214.trap` | `bin_table` | `int` | 3 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s15215.transportation_npc` | `bin_table` | `int` | 1 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s15216.region` | `bin_table` | `int` | 1 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s15216.transportation_npc` | `bin_table` | `int` | 1 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s15218.navipoint` | `bin_table` | `int` | 1333 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s15218.region` | `bin_table` | `int` | 19 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s15219.region` | `bin_table` | `int` | 1 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s15219.transportation_npc` | `bin_table` | `int` | 1 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s15228.transportation_npc` | `bin_table` | `int` | 1 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s19286.interactPointStuff` | `bin_table` | `int` | 54 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s19286.navipoint` | `bin_table` | `int` | 204 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s19286.region` | `bin_table` | `int` | 14 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s19286.transportation_npc` | `bin_table` | `int` | 4 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s19286.trap` | `bin_table` | `int` | 4 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s19287.interactPointStuff` | `bin_table` | `int` | 481 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s19287.navipoint` | `bin_table` | `int` | 1484 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s19287.region` | `bin_table` | `int` | 19 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s19287.transportation_npc` | `bin_table` | `int` | 15 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s19291.navipoint` | `bin_table` | `int` | 1 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s19291.transportation_npc` | `bin_table` | `int` | 1 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s19326.navipoint` | `bin_table` | `int` | 10 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s19326.transportation_npc` | `bin_table` | `int` | 1 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s21059.transportation_npc` | `bin_table` | `int` | 1 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s22004.trap` | `bin_table` | `int` | 1 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s22005.navipoint` | `bin_table` | `int` | 81 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s22011.navipoint` | `bin_table` | `int` | 4 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s80227.navipoint` | `bin_table` | `int` | 179 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s80227.transportation_npc` | `bin_table` | `int` | 5 | 模板 | `hexm/client/world/worldm.pyc:1480` |

</details>

<details>
<summary>七星秘宝场景（1）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `spaces.s1035.region` | `bin_table` | `int` | 1 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |

</details>

<details>
<summary>帮派试炼场景（1）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `spaces.s1070.bossArea` | `bin_table` | `int` | 1 | 模板 | `hexm/client/entity_new/component/wanfa/modules/wanfa_util.pyc:22` |

</details>

<details>
<summary>战场与剑冢场景（2）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| A | `spaces.s24001.interactPointStuff` | `bin_table` | `int` | 1 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| A | `spaces.s24001.trap` | `bin_table` | `int` | 8 | 模板 | `hexm/common/space_common.pyc:1144` |

</details>

<details>
<summary>训练木桩场景（31）</summary>

| 优先级 | 表名 | 类型 | 键型 | 行数 | 依据 | 引用模块与行号 |
|---|---|---|---|---|---|---|
| B | `spaces.s810.interactPointStuff` | `bin_table` | `int` | 2 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s810.navipoint` | `bin_table` | `int` | 166 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s810.region` | `bin_table` | `int` | 7 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s810.trap` | `bin_table` | `int` | 12 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s811.interactPointStuff` | `bin_table` | `int` | 1 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s811.navipoint` | `bin_table` | `int` | 167 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s811.region` | `bin_table` | `int` | 10 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s811.trap` | `bin_table` | `int` | 5 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s812.interactPointStuff` | `bin_table` | `int` | 1 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s812.navipoint` | `bin_table` | `int` | 84 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s812.npc` | `bin_table` | `int` | 1 | 模板 | `hexm/common/space_common.pyc:1109` |
| B | `spaces.s812.region` | `bin_table` | `int` | 13 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s812.trap` | `bin_table` | `int` | 1 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s813.interactPointStuff` | `bin_table` | `int` | 1 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s813.navipoint` | `bin_table` | `int` | 173 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s813.region` | `bin_table` | `int` | 12 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s813.trap` | `bin_table` | `int` | 5 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s814.interactPointStuff` | `bin_table` | `int` | 1 | 模板 | `hexm/client/service/interact_com/interact_com_service.pyc:2104` |
| B | `spaces.s814.navipoint` | `bin_table` | `int` | 63 | 模板 | `hexm/client/net/entities/avatar_members/imp_navigate.pyc:99` |
| B | `spaces.s814.region` | `bin_table` | `int` | 11 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s814.trap` | `bin_table` | `int` | 9 | 模板 | `hexm/common/space_common.pyc:1144` |
| B | `spaces.s815.region` | `bin_table` | `int` | 9 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s815.transportation_npc` | `bin_table` | `int` | 6 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s816.region` | `bin_table` | `int` | 9 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s816.transportation_npc` | `bin_table` | `int` | 6 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s817.region` | `bin_table` | `int` | 10 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s817.transportation_npc` | `bin_table` | `int` | 10 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s818.region` | `bin_table` | `int` | 7 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s818.transportation_npc` | `bin_table` | `int` | 5 | 模板 | `hexm/client/world/worldm.pyc:1480` |
| B | `spaces.s819.region` | `bin_table` | `int` | 10 | 模板 | `hexm/client/manager/safe_area_manager.pyc:120` |
| B | `spaces.s819.transportation_npc` | `bin_table` | `int` | 7 | 模板 | `hexm/client/world/worldm.pyc:1480` |

</details>

## 四、未注册 C2S 逐条清单

以下参数个数为业务参数总数。若有关键字参数，括号分列位置参数和关键字参数。多种调用形态在同一行中按相同顺序并列。标记“目录”表示重新扫描与原目录按名称和调用数吻合，其他标记表示额外的字节码证据。这里不把同一名称的多处调用累计为多条路由。

<details>
<summary>任务、剧情与探索（20）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| A | `rpc_qianxing_task_back_to_position` | 1 | 目录 | `hexm/client/service/sneak/sneak_service.pyc:223` |
| A | `rpc_task_npc_start_navigation` | 4 | 目录 | `hexm/client/gui/controller/common/task_dialog.pyc:870` |
| A | `task_try_finish_transfer` | 1 | 目录 | `hexm/client/manager/navigate_manager.pyc:298` |
| B | `adventure_exchange_confirm` | 1 | 目录 | `hexm/client/gui/controller/adventure/adventure_double_confirm.pyc:205` |
| B | `adventure_exchange_request` | 1 | 目录 | `hexm/client/gui/controller/adventure/adventure_double_confirm.pyc:203` |
| B | `adventure_request_add_tianji` | 1 | 目录 | `hexm/client/service/adventure/adventure_service.pyc:126` |
| B | `adventure_team_get_avail_exchange` | 0 | 目录 | `hexm/client/gui/controller/adventure/adventure_double_confirm.pyc:214`<br>`hexm/client/manager/npc_func.pyc:1342` |
| B | `adventure_team_vote_choice` | 2 | 目录 | `hexm/client/service/adventure/adventure_service.pyc:138` |
| B | `adventure_trick_from_client` | 1 | 目录 | `hexm/client/service/adventure/adventure_service.pyc:141` |
| B | `finish_task_reader` | 1 | 目录 | `hexm/client/service/task/task_service.pyc:1775` |
| B | `rpc_email_fetch_email_task` | 2 | 目录 | `hexm/client/service/emails/email_service.pyc:628` |
| B | `rpc_fetch_retrospection_chapter` | 1 | 目录 | `hexm/client/gui/controller/task_retrospection/task_retrospection_util.pyc:64` |
| B | `rpc_finish_template_photo_task` | 0 | 目录 | `hexm/client/service/screenshot/screenshot_service.pyc:812` |
| B | `rpc_qiyu_miehuo_collide_interactcom` | 1 | 目录 | `hexm/client/service/qiyu_miehuo/qiyu_miehuo_service.pyc:117` |
| B | `rpc_qiyu_miehuo_game_end` | 1 | 目录 | `hexm/client/service/qiyu_miehuo/qiyu_miehuo_service.pyc:93,97,131` |
| B | `rpc_qiyu_miehuo_game_start` | 0 | 目录 | `hexm/client/service/qiyu_miehuo/qiyu_miehuo_service.pyc:56,76` |
| B | `rpc_stop_prologue` | 1（0 位、1 关键字） | 目录 | `hexm/client/net/entities/avatar_members/imp_prologue.pyc:42,48` |
| B | `rpc_storyline_event` | 1 | 目录 | `Sunshine/Storyline/TimeNodes.pyc:291`<br>`Sunshine/Storyline/UiNodes.pyc:135` |
| B | `zhuxian_jieyu_leave` | 0 | 目录 | `hexm/client/service/zhuxian_jieyu/zhuxian_jieyu_service.pyc:129` |
| B | `zhuxian_jieyu_start_collect` | 1 | 目录 | `hexm/client/service/zhuxian_jieyu/zhuxian_jieyu_service.pyc:226` |

</details>

<details>
<summary>大江湖与人物（31）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| A | `rpc_set_npc_alarm_clock_custom_switch` | 1 | 逐指令 | `hexm/client/gui/controller_new/controller_parts/npc_alarm_clock/alarm_clock_setting.pyc:195` |
| A | `rpc_set_npc_alarm_clock_switch` | 1 | 逐指令 | `hexm/client/gui/controller_new/controller_parts/npc_alarm_clock/alarm_clock_setting.pyc:181` |
| B | `biography_clear_notify` | 2 | 目录 | `hexm/client/gui/controller/npc_collection/npc_collection_info.pyc:742,921,1272`<br>`hexm/client/gui/controller/patch/patch_npc_collection_info.pyc:840` |
| B | `npc_pause_patrol` | 1 | 目录 | `hexm/client/service/npc_interaction/npc_interaction.pyc:26` |
| B | `npc_photo_clear_notify` | 2 | 目录 | `hexm/client/service/npc_photo/npc_photo_service.pyc:221` |
| B | `npc_recycle_do_recycle` | 2 | 目录 | `hexm/client/service/npc_recycle/npc_recycle_service.pyc:17` |
| B | `npc_restart_patrol` | 1 | 目录 | `hexm/client/service/npc_interaction/npc_interaction.pyc:30` |
| B | `qingyi_level_up` | 1 | 目录 | `hexm/client/service/npc_lover/npc_lover_service.pyc:315` |
| B | `rpc_add_custom_alarm_clock` | 1 | 目录 | `hexm/client/gui/controller_new/controller_parts/npc_alarm_clock/alarm_clock_setting.pyc:479` |
| B | `rpc_bigjianghu_collision_happen` | 1 | 目录 | `hexm/client/service/world_common/world_common_trigger_class.pyc:149` |
| B | `rpc_bigjianghu_curr_state_name_sync` | 1 | 目录 | `hexm/client/service/world_common/world_common_service.pyc:269` |
| B | `rpc_bigjianghu_play_animation` | 2 | 目录 | `hexm/client/service/world_common/world_common_trigger_class.pyc:25` |
| B | `rpc_bigjianghu_play_skill` | 1 | 目录 | `hexm/client/service/world_common/world_common_trigger_class.pyc:76` |
| B | `rpc_chat_get_npc_history` | 1 | 目录 | `hexm/client/service/npc_chat/npc_chat_service.pyc:149` |
| B | `rpc_chat_send_dialog_to_npc` | 2 | 目录 | `hexm/client/service/npc_chat/npc_chat_service.pyc:160` |
| B | `rpc_dress_npc_view` | 2 | 目录 | `hexm/client/service/equip/equip_service.pyc:1502` |
| B | `rpc_npc_collide_by_no` | 4 | 目录 | `hexm/client/entity_new/component/local_collision/player_local_collision.pyc:68` |
| B | `rpc_npc_equip_view_dyeing` | 4 | 目录 | `hexm/client/service/equip/equip_service.pyc:1519` |
| B | `rpc_npc_unlock_dyeing_plan` | 3 | 目录 | `hexm/client/service/equip/equip_service.pyc:1511` |
| B | `rpc_npc_use_dyeing_plan` | 3 | 目录 | `hexm/client/service/equip/equip_service.pyc:1515` |
| B | `rpc_set_npc_alarm_clock_activity_tags` | 1 | 目录 | `hexm/client/gui/controller_new/controller_parts/npc_alarm_clock/alarm_clock_setting.pyc:204` |
| B | `rpc_set_npc_alarm_clock_npcs` | 1 | 目录 | `hexm/client/gui/controller_new/controller_parts/npc_alarm_clock/alarm_clock_setting.pyc:228` |
| B | `rpc_sew_npc_view` | 1 | 目录 | `hexm/client/service/equip/equip_service.pyc:1523` |
| B | `rpc_take_off_npc_view` | 2 | 目录 | `hexm/client/service/equip/equip_service.pyc:1506` |
| B | `rpc_unlock_npc_token` | 1 | 目录 | `hexm/client/service/npc_lover/npc_lover_service.pyc:130` |
| B | `rpc_update_custom_alarm_clock` | 2 | 目录 | `hexm/client/gui/controller_new/controller_parts/npc_alarm_clock/alarm_clock_create.pyc:124,158`<br>`hexm/client/service/npc_alarm_clock/npc_alarm_clock_service.pyc:326` |
| B | `rpc_upgrade_npc_token` | 1 | 目录 | `hexm/client/service/npc_lover/npc_lover_service.pyc:163` |
| B | `rpc_upstar_npc_token` | 1 | 目录 | `hexm/client/service/npc_lover/npc_lover_service.pyc:195` |
| B | `rpc_xiayi_delete_clue` | 1 | 目录 | `hexm/client/service/xiayi/xiayi_service.pyc:60` |
| B | `rpc_xiayi_select_clue` | 2 | 目录 | `hexm/client/service/xiayi/xiayi_service.pyc:43` |
| B | `try_get_npc_mapping` | 1 | 目录 | `hexm/client/manager/npc_func.pyc:744` |

</details>

<details>
<summary>等级、属性与战斗技能（8）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| B | `acupoint_unlock` | 1 | 目录 | `hexm/client/service/acupoint/acupoint_service.pyc:28` |
| B | `acupoint_upgrade` | 1 | 目录 | `hexm/client/service/acupoint/acupoint_service.pyc:37` |
| B | `rpc_anqi_equip` | 3 | 目录 | `hexm/client/service/interact_com/anqi_service.pyc:114` |
| B | `rpc_skill_intensify` | 2 | 目录 | `hexm/client/service/skills/skill_upgrade_handler.pyc:68` |
| B | `rpc_skill_intensify_by_gold` | 3 | 目录 | `hexm/client/service/skills/skill_upgrade_handler.pyc:72` |
| B | `rpc_skill_intensify_by_stuff` | 3 | 目录 | `hexm/client/service/skills/skill_upgrade_handler.pyc:92` |
| B | `xuli_skill_first_use` | 1 | 目录 | `hexm/client/entity_new/component/skill_state/skill_state_xuli.pyc:26` |
| B | `xuli_skill_interrupt` | 1 | 目录 | `hexm/client/entity_new/component/skill_state/skill_state_xuli.pyc:103` |

</details>

<details>
<summary>秘籍与武学（17）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| A | `rpc_secret_book_fair_lunjian_equip` | 1 | 目录 | `hexm/client/service/secret_book/secret_book_service.pyc:168` |
| B | `rpc_exchange_bind_secret_book_point` | 2 | 目录 | `hexm/client/service/secret_book/secret_book_service.pyc:249` |
| B | `rpc_exchange_bind_secret_book_point_multi` | 1 | 目录 | `hexm/client/gui/controller/bag_new/bag_batch_operate/bag_batch_type.pyc:1339`<br>`hexm/client/gui/controller/bag_new/secretbook_decompose_float.pyc:119` |
| B | `rpc_exchange_secret_book_point` | 2 | 目录 | `hexm/client/service/secret_book/secret_book_service.pyc:245` |
| B | `rpc_exchange_secret_book_point_multi` | 1 | 目录 | `hexm/client/gui/controller/shop/npc_shop/npc_secretbook_shop.pyc:174` |
| B | `rpc_memory_wuxue_ai_fire_event` | 2 | 目录 | `hexm/client/gui/controller/skills/slot_skill_button.pyc:205`<br>`hexm/client/service/lost_skill/lost_skill_service.pyc:220` |
| B | `rpc_memory_wuxue_inlay` | 1 | 目录 | `hexm/client/gui/controller/martial_memory/martial_memory_resonate.pyc:520` |
| B | `rpc_memory_wuxue_shengduan` | 2 | 目录 | `hexm/client/gui/controller/martial_memory/martial_memory_train.pyc:660,667` |
| B | `rpc_memory_wuxue_skill_teach` | 0 | 目录 | `hexm/client/service/lost_skill/lost_skill_service.pyc:207` |
| B | `rpc_memory_wuxue_upgrade` | 1 | 目录 | `hexm/client/gui/controller/martial_memory/martial_memory_common.pyc:40` |
| B | `rpc_secret_book_bao_xia_bang_kai` | 5 | 目录 | `hexm/client/service/stuff/stuff_service.pyc:1762` |
| B | `rpc_secret_book_comfirm_refine` | 1 | 目录 | `hexm/client/service/secret_book/secret_book_service.pyc:219` |
| B | `rpc_secret_book_dunwu` | 1 | 目录 | `hexm/client/service/secret_book/secret_book_service.pyc:336` |
| B | `rpc_secret_book_dunwu_revert` | 1 | 目录 | `hexm/client/gui/controller/secret_book/secret_book_enlightened.pyc:528` |
| B | `rpc_secret_book_refine` | 1 | 目录 | `hexm/client/service/secret_book/secret_book_service.pyc:210` |
| B | `rpc_secret_book_swap_book` | 2 | 目录 | `hexm/client/gui/controller/secret_book/secret_book_change.pyc:333` |
| B | `rpc_secret_book_swap_book_with_No` | 2 | 目录 | `hexm/client/gui/controller/secret_book/secret_book_change.pyc:329,331`<br>`hexm/client/gui/controller/shop/school_shop/change_school_shop_secret.pyc:295` |

</details>

<details>
<summary>转门派与兵器库（3）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| A | `rpc_diamond_change_by_change_school` | 2 | 目录 | `hexm/client/gui/controller/shop/school_shop/change_school_shop_gem.pyc:427` |
| A | `rpc_dragon_diamond_change_school_prop` | 1 | 目录 | `hexm/client/gui/controller/longshouyu/lsy_transform.pyc:649` |
| A | `rpc_dragon_diamond_change_school_skill` | 2 | 目录 | `hexm/client/gui/controller/longshouyu/lsy_transform.pyc:652` |

</details>

<details>
<summary>宗门与弟子（28）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| B | `rpc_zongmen_disciple_cg` | 3 | 目录 | `hexm/client/gui/controller/zongmen/buildings/zongmen_building_transform.pyc:753,758`<br>`hexm/client/service/zongmen/handlers/zongmen_skill_gongfa_handler.pyc:50` |
| B | `rpc_zongmen_disciple_change_school` | 2 | 目录 | `hexm/client/gui/controller/zongmen/main/zongmen_peiyang_info.pyc:197`<br>`hexm/client/gui/controller/zongmen/peiyang/zongmen_peiyang_info.pyc:198` |
| B | `rpc_zongmen_disciple_equip_option_passive_skill` | 4 | 目录 | `hexm/client/gui/controller/zongmen/peiyang/zongmen_jingmai_skill_info.pyc:233` |
| B | `rpc_zongmen_disciple_interrupt_cg` | 1 | 目录 | `hexm/client/gui/controller/zongmen/buildings/zongmen_building_transform.pyc:771`<br>`hexm/client/service/zongmen/handlers/zongmen_skill_gongfa_handler.pyc:59` |
| B | `rpc_zongmen_disciple_interrupt_study_book` | 2 | 目录 | `hexm/client/gui/controller/zongmen/buildings/zongmen_building_secretbook.pyc:655`<br>`hexm/client/service/zongmen/handlers/zongmen_skill_gongfa_handler.pyc:36` |
| B | `rpc_zongmen_disciple_interrupt_yanwu` | 2 | 目录 | `hexm/client/gui/controller/zongmen/buildings/zongmen_building_training.pyc:368` |
| B | `rpc_zongmen_disciple_set_book` | 3 | 目录 | `hexm/client/service/zongmen/handlers/zongmen_skill_gongfa_handler.pyc:72` |
| B | `rpc_zongmen_disciple_study_book` | 3 | 目录 | `hexm/client/gui/controller/zongmen/buildings/zongmen_building_secretbook.pyc:641`<br>`hexm/client/service/zongmen/handlers/zongmen_skill_gongfa_handler.pyc:27` |
| B | `rpc_zongmen_disciple_unlock_option_passive_skill` | 4 | 目录 | `hexm/client/gui/controller/zongmen/peiyang/zongmen_jingmai_skill_info.pyc:215,230` |
| B | `rpc_zongmen_disciple_yanwu` | 3 | 目录 | `hexm/client/gui/controller/zongmen/buildings/zongmen_start_yanwu_float.pyc:215` |
| B | `rpc_zongmen_finish_attr_transform` | 0 | 目录 | `hexm/client/gui/controller/zongmen/main/zongmen_transform_effect.pyc:56` |
| B | `rpc_zongmen_ignore_random_event` | 1 | 目录 | `hexm/client/gui/controller/faction/faction_event_main.pyc:226` |
| B | `rpc_zongmen_mark_stronghold` | 2 | 目录 | `hexm/client/service/zongmen/handlers/shangzong_map_handler.pyc:43` |
| B | `rpc_zongmen_npc_event_ignore` | 3 | 目录 | `hexm/client/gui/controller/faction/faction_event_main.pyc:229` |
| B | `rpc_zongmen_npc_event_remove` | 3 | 目录 | `hexm/client/gui/controller/faction/faction_event_main.pyc:741` |
| B | `rpc_zongmen_npcshop_buy` | 3 | 目录 | `hexm/client/gui/controller/zongmen/buildings/zongmen_gongfa_book_shop.pyc:410` |
| B | `rpc_zongmen_quick_update_team` | 2 | 目录 | `hexm/client/gui/controller/zongmen/main/zongmen_jiban_member.pyc:363,369`<br>`hexm/client/gui/controller/zongmen/main/zongmen_tihuan.pyc:257`<br>`hexm/client/gui/controller/zongmen/peiyang/zongmen_jiban_member.pyc:362,368` |
| B | `rpc_zongmen_random_event_cmd` | 3 | 目录 | `hexm/client/gui/controller/faction/faction_event_main.pyc:280,316` |
| B | `rpc_zongmen_refresh_random_event` | 2 | 目录 | `hexm/client/gui/controller/faction/faction_event_main.pyc:364,730,942` |
| B | `rpc_zongmen_saodang` | 1 | 目录 | `hexm/client/gui/controller/zongmen/battle/zongmen_pata_pve_states.pyc:76` |
| B | `rpc_zongmen_set_formation` | 3 | 目录 | `hexm/client/gui/controller/zongmen/main/zongmen_buzhen.pyc:232` |
| B | `rpc_zongmen_start_tollgate` | 2 | 目录 | `hexm/client/service/zongmen/handlers/zongmen_tollgate_handler.pyc:153` |
| B | `rpc_zongmen_stronghold_cmd` | 1 | 目录 | `hexm/client/service/zongmen/handlers/shangzong_map_handler.pyc:28` |
| B | `rpc_zongmen_team_add_hp` | 2 | 目录 | `hexm/client/gui/controller/zongmen/main/zongmen_chiyao.pyc:385` |
| B | `rpc_zongmen_team_change_pos` | 3 | 目录 | `hexm/client/gui/controller/zongmen/main/zongmen_shangzhen.pyc:1240,1282` |
| B | `rpc_zongmen_team_cmd` | 3 | 目录 | `hexm/client/gui/controller/zongmen/battle/zongmen_pvp_main.pyc:361,445`<br>`hexm/client/manager/match_manager.pyc:257`<br>`hexm/client/service/zongmen/zongmen_service.pyc:879,886,890` |
| B | `rpc_zongmen_tollgate_repeat` | 3 | 目录 | `hexm/client/service/zongmen/handlers/zongmen_tollgate_handler.pyc:151` |
| B | `rpc_zongmen_update_team` | 4 | 目录 | `hexm/client/gui/controller/zongmen/main/zongmen_shangzhen.pyc:883,1230,1288` |

</details>

<details>
<summary>装备、宝石与方案（24）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| A | `rpc_transfer_diamond_equip` | 4（3 位、1 关键字） | 目录 | `hexm/client/gui/handler/pick_stuff.pyc:261` |
| B | `equip_engrave` | 2 | 目录 | `hexm/client/service/equip/equip_studio_service.pyc:105` |
| B | `equip_rebuild_by_equip_no` | 8 | 目录 | `hexm/client/service/equip/equip_studio_service.pyc:316` |
| B | `equip_rebuild_help_auth` | 2 | 目录 | `hexm/client/service/equip/equip_studio_service.pyc:284` |
| B | `equip_refine_fate_help` | 1 | 目录 | `hexm/client/service/equip/equip_studio_service.pyc:157` |
| B | `equip_refine_fate_help_other` | 4 | 目录 | `hexm/client/service/equip/equip_studio_service.pyc:189` |
| B | `equip_reset_rebuild_tag_by_client` | 0 | 目录 | `hexm/client/gui/controller/equip_workshop/equip_rebuild.pyc:218` |
| B | `query_player_equips` | 3（0 位、3 关键字） | 目录 | `hexm/client/service/misc/misc_service.pyc:129` |
| B | `rpc_active_refine_plan` | 2 | 目录 | `hexm/client/gui/controller/equip_new/equip_refine.pyc:647`<br>`hexm/client/gui/controller/equip_new/refine_switch.pyc:114` |
| B | `rpc_clear_equip` | 1 | 目录 | `hexm/client/service/equip/equip_attr_service.pyc:674` |
| B | `rpc_deupstage_equip` | 1 | 目录 | `hexm/client/service/equip/equip_attr_service.pyc:600` |
| B | `rpc_diamond_fangan_open_new` | 1 | 目录 | `hexm/client/gui/controller/equip_new/equip_diamond.pyc:545` |
| B | `rpc_diamond_fangan_switch_number` | 1 | 目录 | `hexm/client/gui/controller/equip_new/equip_diamond.pyc:538`<br>`hexm/client/gui/controller_new/controller_parts/arena_argument/arena_switch_plan.pyc:17` |
| B | `rpc_equip_add_refine_fate` | 1 | 目录 | `hexm/client/service/equip/equip_studio_service.pyc:326` |
| B | `rpc_equip_kezi` | 4 | 目录 | `hexm/client/service/equip/equip_studio_service.pyc:345` |
| B | `rpc_equip_pile_up_multi` | 1 | 目录 | `hexm/client/service/equip/equip_studio_service.pyc:520` |
| B | `rpc_equip_pile_up_one` | 1 | 目录 | `hexm/client/service/equip/equip_studio_service.pyc:514` |
| B | `rpc_equip_swap` | 2 | 目录 | `hexm/client/service/equip/equip_attr_service.pyc:1017` |
| B | `rpc_equip_unpile` | 2 | 目录 | `hexm/client/service/equip/equip_studio_service.pyc:517` |
| B | `rpc_quick_sym_diamond_protected` | 4 | 目录 | `hexm/client/service/equip/equip_attr_service.pyc:470` |
| B | `rpc_set_auto_diamond_to_com_token` | 1 | 目录 | `hexm/client/gui/controller/money_exchange/main.pyc:498`<br>`hexm/client/gui/controller/shop/shop_item/shop_item_detail_new.pyc:751` |
| B | `rpc_sym_diamond_protected` | 3 | 目录 | `hexm/client/service/equip/equip_attr_service.pyc:486` |
| B | `rpc_take_off_all_equips_at_once` | 0 | 目录 | `hexm/client/service/equip/equip_service.pyc:872` |
| B | `rpc_unlock_refine_plan` | 2 | 目录 | `hexm/client/gui/controller/equip_new/equip_inherit.pyc:780`<br>`hexm/client/gui/controller/equip_new/equip_refine.pyc:692`<br>`hexm/client/gui/controller/equip_new/refine_inherit_float.pyc:447`<br>`hexm/client/gui/controller/equip_new/refine_switch.pyc:142` |

</details>

<details>
<summary>人物志、星阵与收藏（18）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| B | `collection_progress_unlock_collection_item` | 1 | 目录 | `hexm/client/service/collection/collect_service.pyc:65` |
| B | `rpc_collection_book_try_fetch_rewards` | 2 | 目录 | `hexm/client/gui/controller/common/common_collection_book.pyc:98` |
| B | `rpc_collection_book_try_view_item` | 2 | 目录 | `hexm/client/gui/controller/common/common_collection_book.pyc:141` |
| B | `rpc_renwuzhi_card_interact_operation` | 1 | 目录 | `hexm/client/gui/controller/card_peiyang/component/renwuzhi_community_blog_item.pyc:961`<br>`hexm/client/gui/controller/card_peiyang/renwuzhi_card_collection.pyc:415`<br>`hexm/client/gui/controller/card_peiyang/renwuzhi_community_publish.pyc:414` |
| B | `rpc_renwuzhi_fuben_start` | 0 | 目录 | `hexm/client/service/renwuzhi_task/renwuzhi_task_service.pyc:278` |
| B | `rpc_renwuzhi_start_makeup` | 2 | 目录 | `hexm/client/gui/controller/persona/persona_makeup.pyc:104,112` |
| B | `tianjige_get_compare_info` | 0 | 目录 | `hexm/client/service/tianjimilu/tianjimilu_service.pyc:585` |
| B | `tianjige_get_ratio_info` | 0 | 目录 | `hexm/client/service/tianjimilu/tianjimilu_service.pyc:590` |
| B | `tianjige_ming_sheng_clue_give` | 1 | 目录 | `hexm/client/gui/controller/chat/new_talk_popo/popo_component/mingsheng_for_help.pyc:73` |
| B | `tianjige_ming_sheng_clue_npc_dialog` | 1 | 目录 | `hexm/client/manager/npc_talk.pyc:1180` |
| B | `tianjige_ming_sheng_collect` | 1 | 目录 | `hexm/client/gui/controller/tianjige/mingsheng/mingsheng_show_photo.pyc:116` |
| B | `tianjige_ming_sheng_delete_mingxinpian` | 1 | 目录 | `hexm/client/gui/controller/tianjige/mingsheng/mingsheng_postcard_share.pyc:80` |
| B | `tianjige_ming_sheng_get_reward` | 1 | 目录 | `hexm/client/gui/controller/tianjige/tianjimilu_main.pyc:1643` |
| B | `tianjige_ming_sheng_save_mingxinpian` | 1 | 目录 | `hexm/client/gui/controller/tianjige/mingsheng/mingsheng_postcard_edit.pyc:339` |
| B | `tianjige_on_npc_chat` | 1 | 目录 | `hexm/client/service/tianjimilu/tianjimilu_service.pyc:483` |
| B | `tianjige_scenery_collect` | 4 | 目录 | `hexm/client/service/scene_photo/scene_photo_service.pyc:82`<br>`hexm/client/service/tianjige_mingsheng_photo/tianjige_mingsheng_service.pyc:109` |
| B | `tianjige_send_clue` | 1 | 目录 | `hexm/client/service/tianjimilu/tianjimilu_service.pyc:611` |
| B | `tianjimilu_get_collection_reward` | 2 | 目录 | `hexm/client/service/tianjimilu/tianjimilu_service.pyc:570` |

</details>

<details>
<summary>神兵、龙栖石与商店（6）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| A | `rpc_dragon_diamond_zlz_compose` | 1 | 目录 | `hexm/client/service/artifact/longshouyu_service.pyc:478` |
| A | `rpc_dragon_diamond_zlz_inlay` | 3 | 目录 | `hexm/client/service/artifact/artifact_forge_service.pyc:936` |
| A | `rpc_dragon_diamond_zlz_remove` | 2 | 目录 | `hexm/client/service/artifact/artifact_forge_service.pyc:927` |
| A | `rpc_dragon_diamond_zlz_replace` | 2 | 目录 | `hexm/client/service/artifact/artifact_forge_service.pyc:945` |
| A | `shenbing_sale_reset_favors` | 1 | 目录 | `hexm/client/service/artifact/artifact_shop_service.pyc:827` |
| A | `shenbing_sale_set_favor` | 3 | 目录 | `hexm/client/service/artifact/artifact_shop_service.pyc:402` |

</details>

<details>
<summary>战斗、伤害与首领（27）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| A | `aggro_get_exact_boss_first_hit_info` | 1 | 目录 | `hexm/client/service/world_boss/world_boss_service.pyc:435` |
| A | `combat_avatar_hit` | 1（0 位、1 关键字） | 模板 | `hexm/client/entity_new/component/sync/common/sync_server_skill.pyc:568` |
| A | `combat_monster_hit` | 1（0 位、1 关键字） | 模板 | `hexm/client/entity_new/component/sync/common/sync_server_skill.pyc:568` |
| A | `mf_addition_create_hitpoint_or_buff` | 1 | 目录 | `hexm/client/entity/magic_field/magic_field.pyc:1071` |
| A | `mf_collide` | 4 | 目录 | `hexm/client/entity/magic_field/component/trigger.pyc:216` |
| A | `mf_effect` | 1（0 位、1 关键字） | 目录 | `hexm/client/entity/magic_field/magic_field.pyc:1160` |
| A | `mf_finish` | 1（0 位、1 关键字） | 逐指令 | `hexm/client/entity/magic_field/magic_field.pyc:1110` |
| A | `mf_hit` | 2（0 位、2 关键字） | 目录 | `hexm/client/entity/magic_field/magic_field.pyc:1035` |
| A | `mf_hit_none` | 2 | 逐指令 | `hexm/client/entity/magic_field/component/core.pyc:239` |
| A | `mf_trigger_hit_by_skill` | 1 | 目录 | `hexm/client/gui/controller/skills/magic_field_fire_panel.pyc:56` |
| B | `ai_callback` | 1 | 目录 | `hexm/client/net/entities/avatar_members/imp_ai.pyc:55` |
| B | `ai_report_collision_change` | 2 | 目录 | `hexm/client/manager/npc_distance_detection/fish_escape_help.pyc:46,49` |
| B | `ai_report_is_qian_xing` | 1 | 目录 | `hexm/client/entity_new/component/sneak/sneak.pyc:53,59`<br>`hexm/client/entity_new/component/state/state_stun.pyc:32`<br>`hexm/client/service/sneak/sneak_service.pyc:104` |
| B | `ai_report_move` | 1 | 目录 | `hexm/client/service/sneak/sneak_service.pyc:80,83` |
| B | `buff_rpc_add` | 1<br>3 | 目录 | `hexm/client/entity_new/component/anim/handlers/anim_cue_handler.pyc:221,231`<br>`hexm/client/service/jump/jump_stage_hit_handler.pyc:69,167`<br>或<br>`hexm/client/service/buff/buff_service.pyc:181` |
| B | `buff_rpc_add_boss_buff` | 4 | 目录 | `hexm/client/entity/magic_field/component/core.pyc:233`<br>`hexm/client/entity/magic_field/magic_field.pyc:937` |
| B | `buff_rpc_remove` | 2 | 目录 | `hexm/client/gui/controller/all_server_war/all_server_war_buff_bag.pyc:505`<br>`hexm/client/service/buff/buff_service.pyc:174` |
| B | `combat_report_skill_cue` | 8（0 位、8 关键字） | 目录 | `hexm/client/entity_new/component/sync/common/sync_server_skill.pyc:500` |
| B | `remove_buff_immediate` | 1 | 目录 | `hexm/client/service/buff/buff_service.pyc:184` |
| B | `remove_other_buff_immediate` | 2 | 目录 | `hexm/client/service/buff/buff_service.pyc:187` |
| B | `revive_inplace_and_leave` | 0 | 目录 | `hexm/client/service/main_player/main_player.pyc:460,462` |
| B | `rpc_add_hit_from` | 2 | 目录 | `hexm/client/entity_new/component/state/state_behit.pyc:366` |
| B | `rpc_client_ai_callback` | 3 | 目录 | `hexm/client/entity_new/npc/battle_npc.pyc:373,383` |
| B | `rpc_get_nearest_navi_point_back` | 2 | 目录 | `hexm/client/net/entities/avatar_members/imp_ai.pyc:102` |
| B | `rpc_get_next_navi_point_back` | 2 | 目录 | `hexm/client/net/entities/avatar_members/imp_ai.pyc:89` |
| B | `rpc_select_target_config` | 1 | 目录 | `hexm/client/service/select_target/select_target_service.pyc:955` |
| B | `rpc_sync_pos_by_buff` | 2 | 目录 | `hexm/client/net/entities/avatar_members/imp_jump.pyc:40` |

</details>

<details>
<summary>正式副本与结算（18）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| A | `auction_fuben_give_up` | 1 | 目录 | `hexm/client/service/auction/auction_service.pyc:701` |
| A | `bot_fellow_enter_in_pause` | 0 | 目录 | `hexm/client/service/bot/fellow_states/state_pause.pyc:19` |
| A | `bot_fellow_leave_from_pause` | 0 | 逐指令 | `hexm/client/service/bot/fellow_states/state_pause.pyc:52` |
| A | `bot_leader_enter_in_pause` | 0 | 目录 | `hexm/client/service/bot/inst_states/state_pause.pyc:19` |
| A | `bot_leader_leave_from_pause` | 0 | 逐指令 | `hexm/client/service/bot/inst_states/state_pause.pyc:49` |
| A | `instance_rescue_confirm` | 1 | 目录 | `hexm/client/service/dungeon_rescue/dungeon_rescue_service.pyc:99,102` |
| A | `instance_rescue_rescuer_confirm` | 1 | 目录 | `hexm/client/service/dungeon_rescue/dungeon_rescue_service.pyc:200` |
| A | `instance_rescue_success` | 2 | 目录 | `hexm/client/service/dungeon_rescue/dungeon_rescue_service.pyc:470` |
| A | `instance_team_get_teammate_boss_reward_assist_num` | 0 | 目录 | `hexm/client/service/optimize/dungeon_optimize_service.pyc:210` |
| A | `rpc_instance_finish_ui` | 1 | 目录 | `hexm/client/gui/controller/arena_single/arena_single_result.pyc:166,171`<br>`hexm/client/gui/controller/arena_single/arena_single_top.pyc:112`<br>`hexm/client/world/space_event_handler_manager.pyc:357` |
| A | `rpc_instance_notify_enter_confirm` | 1 | 目录 | `hexm/client/gui/controller/dungeon/dungeon_large_scale_enter_apply.pyc:90` |
| A | `rpc_instance_set_team_daixin_pids` | 2 | 目录 | `hexm/client/service/instance/instance_service.pyc:386` |
| B | `bot_fellow_client_callback` | 1 | 目录 | `hexm/client/service/bot/fellow_states/state_assistance.pyc:34`<br>`hexm/client/service/bot/fellow_states/state_kill_monsters.pyc:117`<br>`hexm/client/service/bot/fellow_states/state_navigate.pyc:54` |
| B | `bot_leader_client_callback` | 1 | 目录 | `hexm/client/service/bot/fellow_states/state_navigate.pyc:35`<br>`hexm/client/service/bot/fellow_states/state_yesu_huihe.pyc:44`<br>`hexm/client/service/bot/fellow_states/state_yesu_kill_monster.pyc:101`<br>`hexm/client/service/bot/inst_states/state_fightback.pyc:43`<br>`hexm/client/service/bot/inst_states/state_kill_monster.pyc:113`<br>`hexm/client/service/bot/inst_states/state_navigate.pyc:40,65`<br>`hexm/client/service/bot/inst_states/state_yesu_huihe.pyc:44`<br>`hexm/client/service/bot/inst_states/state_yesu_kill_monster.pyc:101` |
| B | `bot_leader_enter_real_kill_monsters` | 0 | 目录 | `hexm/client/service/bot/fellow_states/state_yesu_kill_monster.pyc:87`<br>`hexm/client/service/bot/inst_states/state_kill_monster.pyc:89`<br>`hexm/client/service/bot/inst_states/state_yesu_kill_monster.pyc:87` |
| B | `rpc_get_guild_boss_info` | 0 | 目录 | `hexm/client/service/guild/guild_boss_service.pyc:122` |
| B | `rpc_kill_self` | 0 | 目录 | `hexm/client/gui/controller/dungeon/quick_menu_float.pyc:941` |
| B | `rpc_set_fuben_weather` | 2 | 目录 | `hexm/client/gui/controller/bag_new/stuff_func.pyc:2694` |

</details>

<details>
<summary>队伍与匹配（13）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| A | `rpc_team_set_invite_friend_only` | 1 | 目录 | `hexm/client/gui/controller/camera_setting/custom_setting_config.pyc:221` |
| A | `team_notify_position_clear` | 0 | 目录 | `hexm/client/gui/controller/conduct/conduct_panel.pyc:347` |
| A | `team_notify_position_set` | 1 | 目录 | `hexm/client/gui/controller/conduct/conduct_panel.pyc:321` |
| A | `team_notify_position_unset` | 1 | 目录 | `hexm/client/gui/controller/conduct/conduct_panel.pyc:318` |
| B | `call_other_team_members` | 3（0 位、3 关键字） | 目录 | `hexm/client/entity_new/component/sync/sync_main_player.pyc:85` |
| B | `conduct_clean_all_targets` | 0 | 目录 | `hexm/client/service/conduct/conduct_service.pyc:44` |
| B | `conduct_clean_target` | 1 | 目录 | `hexm/client/service/conduct/conduct_service.pyc:49` |
| B | `conduct_target` | 2 | 目录 | `hexm/client/service/conduct/conduct_service.pyc:40` |
| B | `conduct_team` | 1 | 目录 | `hexm/client/service/conduct/conduct_service.pyc:36` |
| B | `match_waiting_quit` | 0 | 目录 | `hexm/client/gui/controller/hud_match/hud_match_top.pyc:80` |
| B | `rpc_add_team_like_tag` | 1 | 目录 | `hexm/client/service/team/team_all_server_handler.pyc:19` |
| B | `rpc_check_cutscene_in_team` | 1（0 位、1 关键字） | 目录 | `hexm/client/cutscene/cutscene_manager.pyc:376` |
| B | `rpc_delete_team_like_tag` | 1 | 目录 | `hexm/client/service/team/team_all_server_handler.pyc:21` |

</details>

<details>
<summary>论剑、战场与剑冢（49）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| A | `battlefield_add_hangup_time` | 1 | 目录 | `hexm/client/service/battle_field/battle_field_service.pyc:819` |
| A | `battlefield_add_heal` | 0 | 目录 | `hexm/client/service/battle_field/battle_field_service.pyc:846` |
| A | `battlefield_add_level_map` | 0 | 目录 | `hexm/client/service/battle_field/battle_field_service.pyc:609`<br>`hexm/client/service/battle_field/battle_new_service.pyc:617` |
| A | `battlefield_moba_add_hangup_time` | 2 | 目录 | `hexm/client/service/battle_moba/battle_moba_service.pyc:610,612` |
| A | `battlefield_moba_add_level_map` | 0 | 目录 | `hexm/client/service/battle_moba/battle_moba_service.pyc:950` |
| A | `battlefield_moba_end_hangup` | 0 | 目录 | `hexm/client/service/battle_moba/battle_moba_service.pyc:631` |
| A | `battlefield_moba_report` | 1 | 目录 | `hexm/client/service/battle_moba/battle_moba_service.pyc:660` |
| A | `battlefield_new_add_hangup_time` | 1 | 目录 | `hexm/client/service/battle_field/battle_new_service.pyc:833` |
| A | `battlefield_new_add_heal` | 0 | 目录 | `hexm/client/service/battle_field/battle_new_service.pyc:859` |
| A | `battlefield_new_exchange_buff` | 2 | 目录 | `hexm/client/gui/controller/battle_field_new/battle_field_buff.pyc:326` |
| A | `battlefield_new_remove_heal` | 0 | 目录 | `hexm/client/service/battle_field/battle_new_service.pyc:856` |
| A | `battlefield_new_report` | 1 | 目录 | `hexm/client/service/battle_field/battle_new_service.pyc:614` |
| A | `battlefield_remove_heal` | 0 | 目录 | `hexm/client/service/battle_field/battle_field_service.pyc:843` |
| A | `battlefield_report` | 1 | 目录 | `hexm/client/service/battle_field/battle_field_service.pyc:606` |
| A | `chiji_add_fake_dead_buff` | 1 | 目录 | `hexm/client/gui/controller/interaction/handler/battle_grounds_fake_die_handler.pyc:21` |
| A | `fair_lunjian_all_map_bucket` | 0 | 目录 | `hexm/client/service/lunjian/fair_lunjian_service.pyc:244` |
| A | `rpc_battlefield_moba_select_supplement` | 3 | 目录 | `hexm/client/service/battle_moba/battle_moba_service.pyc:639` |
| A | `rpc_chiji_gauanzhan_equips` | 1 | 目录 | `hexm/client/service/misc/misc_service.pyc:121` |
| A | `rpc_chiji_guanzhan_avatar` | 1 | 目录 | `hexm/client/service/battle_grounds/battle_grounds_service.pyc:1121` |
| A | `rpc_chiji_single_horse_mount_down` | 0 | 目录 | `hexm/client/gui/controller/dungeon/right_side_control_buttons.pyc:459,490`<br>`hexm/client/gui/controller/function_button/clear_buff_panel.pyc:137,162`<br>`hexm/client/gui/controller/screenshot/edit_emoji.pyc:919`<br>`hexm/client/service/makeup/makeup_service.pyc:201`<br>`hexm/common/ai_agents/client_agent.pyc:434` |
| B | `battle_team_apply` | 1 | 目录 | `hexm/client/gui/controller/fair_lunjian/fair_lunjian_search_page.pyc:296` |
| B | `battle_team_change_name` | 2 | 目录 | `hexm/client/service/lunjian/fair_lunjian_service.pyc:184` |
| B | `battle_team_deal_apply` | 2 | 目录 | `hexm/client/gui/controller/fair_lunjian/fair_lunjian_add_friend.pyc:136` |
| B | `battle_team_fetch_apply` | 2 | 目录 | `hexm/client/gui/controller/fair_lunjian/fair_lunjian_add_friend.pyc:219,282` |
| B | `battle_team_get_all` | 1 | 目录 | `hexm/client/service/lunjian/fair_lunjian_service.pyc:199` |
| B | `battle_watching_enter` | 8 | 目录 | `hexm/client/service/watch/watch_service.pyc:119` |
| B | `battle_watching_leave` | 0 | 目录 | `hexm/client/service/watch/watch_service.pyc:122` |
| B | `get_battle_team_apply_count` | 0 | 目录 | `hexm/client/service/lunjian/fair_lunjian_service.pyc:475` |
| B | `get_battle_team_rank_by_type` | 1 | 目录 | `hexm/client/service/lunjian/fair_lunjian_service.pyc:202` |
| B | `pvp_level_get_all_battle_normal_reward` | 0<br>1 | 目录 | `hexm/client/service/aojian/aojian_service.pyc:186`<br>或<br>`hexm/client/service/aojian/aojian_service.pyc:190` |
| B | `pvp_level_get_all_task_reward` | 1 | 目录 | `hexm/client/service/aojian/aojian_service.pyc:233,238` |
| B | `pvp_level_get_battle_reward` | 2 | 目录 | `hexm/client/service/aojian/aojian_service.pyc:178` |
| B | `pvp_level_get_reward_box` | 1 | 目录 | `hexm/client/service/aojian/aojian_service.pyc:174` |
| B | `pvp_level_get_task_reward` | 2 | 目录 | `hexm/client/service/aojian/aojian_service.pyc:153` |
| B | `pvp_level_refresh_reward_box` | 1 | 目录 | `hexm/client/service/aojian/aojian_service.pyc:170` |
| B | `pvp_level_refresh_task` | 2 | 目录 | `hexm/client/service/aojian/aojian_service.pyc:161` |
| B | `pvp_level_select_vip_battle_reward` | 3 | 目录 | `hexm/client/service/aojian/aojian_service.pyc:182` |
| B | `qiecuo_invite_enter_space_reply` | 2 | 目录 | `hexm/client/service/arena/arena_service.pyc:209` |
| B | `rpc_pvp_guanzhan_leave_guanzhan_space` | 0 | 目录 | `hexm/client/gui/controller/arena/arena_watch_leave.pyc:57`<br>`hexm/client/service/battle_grounds/battle_grounds_service.pyc:1115`<br>`hexm/client/service/watch/watch_service.pyc:212`<br>`hexm/client/service/youli_battle/chigua_service.pyc:35,444` |
| B | `rpc_pvp_guanzhan_leave_not_back` | 0 | 目录 | `hexm/client/gui/controller/chigua_battle/chigua_jieshuo_ui.pyc:68`<br>`hexm/client/service/youli_battle/chigua_service.pyc:407` |
| B | `rpc_pvp_guanzhan_one_battle` | 2 | 目录 | `hexm/client/service/watch/watch_service.pyc:208` |
| B | `rpc_pvp_guanzhan_one_match_battle` | 1 | 目录 | `hexm/client/gui/controller/league/league_senior_main.pyc:790`<br>`hexm/client/service/lunjian/lunjian_5v5_handler.pyc:520`<br>`hexm/client/service/watch/watch_service.pyc:246`<br>`hexm/client/service/youli_battle/chigua_service.pyc:678` |
| B | `school_pvp_get_battle_data` | 0 | 目录 | `hexm/client/service/school_play/school_play_service.pyc:195` |
| B | `school_pvp_match` | 0 | 目录 | `hexm/client/service/school_play/school_play_service.pyc:189` |
| B | `school_pvp_remove_match` | 0 | 目录 | `hexm/client/service/school_play/school_play_service.pyc:192` |
| B | `search_battle_team` | 1 | 目录 | `hexm/client/service/lunjian/fair_lunjian_service.pyc:205` |
| B | `wanfa_event_cancel_jiesuan_timer` | 0 | 目录 | `hexm/client/gui/controller/common_page/common_mid_leave_pvp_result_ui.pyc:73`<br>`hexm/client/gui/controller/common_page/common_result_ui.pyc:415`<br>`hexm/client/gui/controller_new/controller_parts/langrensha/langrensha_jiesuan_mid.pyc:53` |
| B | `wanfa_event_confirm_in_jiesuan_ui` | 0 | 目录 | `hexm/client/entity/component/common_play_wanfa/modules/lx_run.pyc:415`<br>`hexm/client/gui/controller/battle_moba/battle_moba_result.pyc:558`<br>`hexm/client/gui/controller/chigua_battle/lixia_feed_panel.pyc:192,253`<br>`hexm/client/gui/controller/chuchen/chuchen_result.pyc:112`<br>`hexm/client/gui/controller/common_page/common_mid_leave_pvp_result_ui.pyc:206`<br>`hexm/client/gui/controller/common_page/common_mid_leave_pvp_result_ui_baiguoyizhi.pyc:45,55`<br>`hexm/client/gui/controller/common_page/common_pvp_result_ui.pyc:616`<br>`hexm/client/gui/controller/common_page/common_result_ui.pyc:199,367`<br>`hexm/client/gui/controller/delicious_dish/delicious_dish_result.pyc:109`<br>`hexm/client/gui/controller/grave_run/grave_run_jiesuan.pyc:234`<br>`hexm/client/gui/controller/lx_run/lixia_feed_panel.pyc:192,253`<br>`hexm/client/gui/controller/match_activity/catch_assassin/catch_assassin_result_panel.pyc:70`<br>`hexm/client/gui/controller/persona_play_poker/persona_poker_settlement.pyc:89`<br>`hexm/client/gui/controller/tongqu/jiyuchengshan_result.pyc:213`<br>`hexm/client/gui/controller_new/controller_parts/langrensha/langrensha_jiesuan.pyc:718,724`<br>`hexm/client/gui/controller_new/controller_parts/langrensha/langrensha_jiesuan_mid.pyc:40`<br>`hexm/client/gui/controller_new/controller_parts/langrensha/langrensha_player.pyc:168` |
| B | `wanfa_event_ready_confirm` | 0 | 目录 | `hexm/client/gui/controller/common_page/common_confirm_states.pyc:59`<br>`hexm/client/gui/controller/common_page/common_pvp_top.pyc:214`<br>`hexm/client/gui/controller/persona_play_poker/persona_poker_main_hall.pyc:349` |

</details>

<details>
<summary>帮派与势力（102）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| A | `guild_declare_war_enter_alliance_battle` | 2 | 目录 | `hexm/client/service/guild/guild_declare_service.pyc:358` |
| A | `guild_force_battle_buy_material` | 2 | 目录 | `hexm/client/service/guild/guild_battle_service.pyc:323` |
| A | `guild_force_battle_change_commander` | 1 | 目录 | `hexm/client/service/guild/guild_battle_service.pyc:353` |
| A | `guild_force_battle_get_team_info` | 0 | 目录 | `hexm/client/service/guild/guild_battle_service.pyc:413` |
| A | `guild_force_battle_give_command` | 1 | 目录 | `hexm/client/service/guild/guild_battle_service.pyc:503` |
| A | `guild_force_battle_interact_npc` | 2 | 目录 | `hexm/client/service/guild/guild_battle_service.pyc:350` |
| A | `guild_force_battle_up_level` | 0 | 目录 | `hexm/client/service/guild/guild_battle_service.pyc:321` |
| A | `guild_force_battle_use_material` | 2 | 目录 | `hexm/client/service/guild/guild_battle_service.pyc:328,333` |
| A | `rpc_get_guild_bank_stuffs_data` | 1 | 目录 | `hexm/client/gui/controller/guild_bank/guild_bank_for_task.pyc:172` |
| A | `rpc_guild_add_stuff_to_bank` | 2 | 目录 | `hexm/client/gui/controller/guild_bank/guild_bank_save_confirm.pyc:61` |
| A | `rpc_guild_bank_expand_capacity` | 1 | 目录 | `hexm/client/service/guild/guild_bank_handler.pyc:89` |
| A | `rpc_guild_bank_give_back_stuff` | 3 | 目录 | `hexm/client/gui/controller/guild_bank/guild_bank_save_confirm.pyc:147` |
| A | `rpc_guild_bank_set_authority` | 3 | 目录 | `hexm/client/service/guild/guild_bank_handler.pyc:106` |
| A | `rpc_guild_declare_war_apply_alliance` | 1 | 目录 | `hexm/client/gui/controller/guild/guild_declare/guild_declare_guild.pyc:226` |
| A | `rpc_guild_declare_war_cancel_alliance` | 1 | 目录 | `hexm/client/service/guild/guild_declare_service.pyc:334` |
| A | `rpc_guild_declare_war_cancel_enemy` | 1 | 目录 | `hexm/client/service/guild/guild_declare_service.pyc:344` |
| A | `rpc_guild_declare_war_choose_revive_place` | 1 | 目录 | `hexm/client/gui/controller/guild/guild_declare/guild_declare_battle_revival_choose.pyc:35` |
| A | `rpc_guild_declare_war_get_relationship_info` | 0 | 目录 | `hexm/client/gui/controller/guild/guild_declare/guild_declare_relationship.pyc:362` |
| A | `rpc_guild_declare_war_invite_alliance_to_war` | 1 | 目录 | `hexm/client/service/guild/guild_declare_service.pyc:409` |
| A | `rpc_guild_declare_war_reply_alliance_application` | 2 | 目录 | `hexm/client/service/guild/guild_declare_service.pyc:67` |
| A | `rpc_guild_declare_war_set_enemy` | 1 | 目录 | `hexm/client/gui/controller/guild/guild_declare/guild_declare_guild.pyc:242` |
| A | `rpc_guild_declare_war_use_avoid_war_stuff` | 0 | 目录 | `hexm/client/service/guild/guild_declare_service.pyc:293` |
| A | `rpc_guild_declare_war_use_guild_skill` | 2 | 目录 | `hexm/client/service/guild/guild_declare_service.pyc:329` |
| A | `rpc_guild_force_battle_use_force_guest_skill` | 1 | 目录 | `hexm/client/service/delivery/delivery_guild_battle_service.pyc:101` |
| A | `rpc_guild_sit_set_aoi_num` | 1 | 逐指令 | `hexm/client/service/optimize/wanfa_optimize_service.pyc:517` |
| B | `force_set_manifesto` | 1 | 目录 | `hexm/client/service/forces/forces_service.pyc:487` |
| B | `forces_get_forces_all_score` | 1 | 目录 | `hexm/client/service/forces/forces_service.pyc:468` |
| B | `get_all_cur_event` | 0 | 目录 | `hexm/client/service/forces/forces_service.pyc:501` |
| B | `get_force_member_info` | 1 | 目录 | `hexm/client/service/forces/forces_service.pyc:539` |
| B | `get_shilizhan_panacea_task_info` | 0 | 目录 | `hexm/client/service/forces/forces_service.pyc:682` |
| B | `guild_send_email` | 2 | 目录 | `hexm/client/service/guild/guild_mail_handler.pyc:108` |
| B | `navigate_guild_force_battle_to_pos` | 0 | 目录 | `hexm/client/gui/controller/guild_battle/guild_battle_info.pyc:543`<br>`hexm/client/gui/controller/guild_battle2/guild_battle_info.pyc:560`<br>`hexm/client/service/main_player/main_player.pyc:415` |
| B | `request_fetch_force_task` | 2 | 目录 | `hexm/client/service/forces/forces_service.pyc:685` |
| B | `rpc_confirm_guild_raward_choice` | 2 | 目录 | `hexm/client/gui/handler/common.pyc:241` |
| B | `rpc_declare_war_reply_gather` | 1 | 目录 | `hexm/client/gui/controller/team/team_confirm.pyc:1705`<br>`hexm/client/service/guild/guild_declare_service.pyc:545` |
| B | `rpc_enable_guild_invite` | 1 | 目录 | `hexm/client/gui/controller/camera_setting/custom_setting_config.pyc:227` |
| B | `rpc_force_faction_set_faction` | 4 | 目录 | `hexm/client/manager/npc_func.pyc:978` |
| B | `rpc_guild_auction_bid` | 3 | 目录 | `hexm/client/gui/controller/guild/guild_auction_detail.pyc:239` |
| B | `rpc_guild_be_full_mem` | 2（0 位、2 关键字） | 目录 | `hexm/client/service/guild/guild_member_handler.pyc:366` |
| B | `rpc_guild_buy_stuff` | 2（0 位、2 关键字） | 目录 | `hexm/client/service/guild/guild_property_handler.pyc:173` |
| B | `rpc_guild_change_bonus_rate` | 1 | 目录 | `hexm/client/gui/controller_new/controller_parts/guild/guild_bonus_rate.pyc:67` |
| B | `rpc_guild_change_boss_time` | 2 | 目录 | `hexm/client/service/guild/guild_boss_service.pyc:130` |
| B | `rpc_guild_change_force` | 2 | 目录 | `hexm/client/service/guild/guild_service.pyc:905` |
| B | `rpc_guild_change_guild_intro` | 1（0 位、1 关键字） | 目录 | `hexm/client/service/guild/guild_property_handler.pyc:137` |
| B | `rpc_guild_change_guild_name` | 1（0 位、1 关键字） | 目录 | `hexm/client/service/guild/guild_property_handler.pyc:148`<br>`hexm/client/service/guild/guild_service.pyc:516` |
| B | `rpc_guild_change_medal_text` | 3（0 位、3 关键字） | 目录 | `hexm/client/service/guild/guild_member_handler.pyc:233` |
| B | `rpc_guild_choose_force_task` | 3 | 目录 | `hexm/client/service/guild/guild_activity_handler.pyc:56` |
| B | `rpc_guild_commit_force` | 0 | 目录 | `hexm/client/service/guild/guild_service.pyc:512` |
| B | `rpc_guild_commit_force_battle_guest_feast` | 1（0 位、1 关键字） | 目录 | `hexm/client/service/guild/guild_feast_handler.pyc:191` |
| B | `rpc_guild_commit_guest_feast` | 1（0 位、1 关键字） | 目录 | `hexm/client/service/guild/guild_feast_handler.pyc:32` |
| B | `rpc_guild_daily_donate` | 1 | 目录 | `hexm/client/gui/controller/guild/guild_donate_banggong.pyc:151`<br>`hexm/client/service/guild/guild_service.pyc:1255` |
| B | `rpc_guild_declare_gather_member` | 0 | 目录 | `hexm/client/gui/controller/guild/guild_declare/guild_declare_battle_float.pyc:160`<br>`hexm/client/service/guild/guild_declare_service.pyc:285` |
| B | `rpc_guild_degrade_guest` | 1 | 目录 | `hexm/client/service/guild/guild_service.pyc:548` |
| B | `rpc_guild_demise` | 1 | 目录 | `hexm/client/service/guild/guild_property_handler.pyc:283` |
| B | `rpc_guild_demotion_title` | 1（0 位、1 关键字） | 目录 | `hexm/client/service/guild/guild_member_handler.pyc:335` |
| B | `rpc_guild_finish_force_battle_feast` | 0 | 目录 | `hexm/client/service/guild/guild_feast_handler.pyc:255` |
| B | `rpc_guild_fire_guest` | 1 | 目录 | `hexm/client/service/guild/guild_service.pyc:976` |
| B | `rpc_guild_get_citan_time` | 0 | 目录 | `hexm/client/service/guild/guild_activity_handler.pyc:213` |
| B | `rpc_guild_get_force_battle2_player_list` | 0 | 目录 | `hexm/client/service/guild/guild_battle_service.pyc:410` |
| B | `rpc_guild_get_force_battle_history_seasons` | 1 | 目录 | `hexm/client/service/guild/guild_battle_service.pyc:106` |
| B | `rpc_guild_get_force_battle_season_history` | 2 | 目录 | `hexm/client/service/guild/guild_battle_service.pyc:113` |
| B | `rpc_guild_hand_force_battle_feast_stuffs` | 1（0 位、1 关键字） | 目录 | `hexm/client/service/guild/guild_feast_handler.pyc:215` |
| B | `rpc_guild_hand_force_exp_stuff` | 1 | 目录 | `hexm/client/service/guild/guild_service.pyc:569` |
| B | `rpc_guild_hand_xingshang_stuff` | 1 | 目录 | `hexm/client/service/guild/guild_service.pyc:576` |
| B | `rpc_guild_help_force_battle_feast_stuffs` | 5（0 位、5 关键字） | 目录 | `hexm/client/service/guild/guild_feast_handler.pyc:245` |
| B | `rpc_guild_hire_guest` | 1 | 目录 | `hexm/client/service/guild/guild_service.pyc:528` |
| B | `rpc_guild_modify_receive_gather_info` | 1 | 目录 | `hexm/client/gui/controller/guild/guild_declare/guild_declare_fight.pyc:237` |
| B | `rpc_guild_random_join_all` | 0 | 目录 | `hexm/client/service/guild/guild_member_handler.pyc:168` |
| B | `rpc_guild_reply_request_all_no` | 1（0 位、1 关键字） | 目录 | `hexm/client/service/guild/guild_member_handler.pyc:124` |
| B | `rpc_guild_reply_request_all_yes` | 1（0 位、1 关键字） | 目录 | `hexm/client/service/guild/guild_member_handler.pyc:137` |
| B | `rpc_guild_request_force_battle_feast_again` | 1 | 目录 | `hexm/client/service/guild/guild_feast_handler.pyc:234` |
| B | `rpc_guild_request_force_battle_feast_stuffs` | 1（0 位、1 关键字） | 目录 | `hexm/client/service/guild/guild_feast_handler.pyc:224` |
| B | `rpc_guild_send_all_message` | 1 | 目录 | `hexm/client/service/guild/guild_service.pyc:531` |
| B | `rpc_guild_set_adjust_start_time` | 2 | 目录 | `hexm/client/service/guild/guild_service.pyc:1011` |
| B | `rpc_guild_set_applicant_auto_accept` | 1 | 目录 | `hexm/client/service/guild/guild_service.pyc:1048` |
| B | `rpc_guild_set_auto_combine_flag` | 1 | 目录 | `hexm/client/service/guild/guild_service.pyc:519` |
| B | `rpc_guild_set_joining_requirements` | 1 | 目录 | `hexm/client/service/guild/guild_service.pyc:1122` |
| B | `rpc_guild_sit_cancel` | 0 | 目录 | `hexm/client/service/guild/guild_practice_handler.pyc:241` |
| B | `rpc_guild_sit_help_dunwu_cancel` | 0 | 目录 | `hexm/client/service/guild/guild_practice_handler.pyc:726` |
| B | `rpc_guild_sit_help_dunwu_finish` | 1 | 目录 | `hexm/client/entity_new/component/state/state_guild_sit.pyc:188` |
| B | `rpc_guild_sit_help_dunwu_start` | 1 | 目录 | `hexm/client/entity_new/component/state/state_guild_sit.pyc:163` |
| B | `rpc_guild_sit_use_dunwu_stuff` | 0 | 目录 | `hexm/client/service/guild/guild_practice_handler.pyc:255` |
| B | `rpc_guild_task_hand_stuff_from_bank` | 1 | 目录 | `hexm/client/gui/controller/guild_bank/guild_bank_for_task.pyc:470` |
| B | `rpc_guild_upgrade` | 0 | 目录 | `hexm/client/service/guild/guild_property_handler.pyc:275` |
| B | `rpc_guild_upgrade_guest` | 1 | 目录 | `hexm/client/service/guild/guild_service.pyc:545` |
| B | `rpc_guild_vote_change_force` | 1 | 目录 | `hexm/client/service/guild/guild_service.pyc:937` |
| B | `rpc_set_force_event_read` | 1 | 目录 | `hexm/client/service/forces/forces_service.pyc:709` |
| B | `shilizhan_apply_enter` | 2 | 目录 | `hexm/client/service/forces/forces_service.pyc:641,646` |
| B | `shilizhan_collect_flag` | 1 | 目录 | `hexm/client/service/forces/forces_service.pyc:895` |
| B | `shilizhan_force_mode` | 0 | 目录 | `hexm/client/service/forces/forces_service.pyc:703` |
| B | `shilizhan_get_advantage` | 0 | 目录 | `hexm/client/service/forces/forces_service.pyc:608` |
| B | `shilizhan_get_all_battle_info` | 0 | 目录 | `hexm/client/service/forces/forces_service.pyc:612` |
| B | `shilizhan_get_backup_task_info` | 0 | 目录 | `hexm/client/service/forces/forces_service.pyc:672` |
| B | `shilizhan_get_battle_info` | 0 | 目录 | `hexm/client/gui/controller/forces/force_battle/force_battle_top.pyc:92`<br>`hexm/client/service/forces/forces_service.pyc:679` |
| B | `shilizhan_get_battle_result` | 0 | 目录 | `hexm/client/service/forces/forces_service.pyc:675` |
| B | `shilizhan_leave` | 0 | 目录 | `hexm/client/gui/controller/dungeon/dungeon_leave_back.pyc:971`<br>`hexm/client/gui/controller/forces/force_battle/force_battle_exit.pyc:138`<br>`hexm/client/service/forces/forces_service.pyc:651` |
| B | `shilizhan_pick_backup_task` | 0 | 目录 | `hexm/client/service/forces/forces_service.pyc:666` |
| B | `shilizhan_pick_panacea_task` | 1 | 目录 | `hexm/client/service/forces/forces_service.pyc:669` |
| B | `shilizhan_pull_finish_info` | 0 | 目录 | `hexm/client/service/forces/forces_service.pyc:706` |
| B | `shilizhan_pull_guild_one_rank` | 2 | 目录 | `hexm/client/service/forces/forces_service.pyc:663` |
| B | `shilizhan_pull_person_one_rank` | 2 | 目录 | `hexm/client/service/forces/forces_service.pyc:657` |
| B | `shilizhan_vote` | 3 | 目录 | `hexm/client/service/forces/forces_service.pyc:599` |

</details>

<details>
<summary>社交、师徒与门派日常（36）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| A | `friend_add_enemy` | 2 | 转发 | `hexm/client/service/friend/friend_service.pyc:114` |
| B | `chat_del_history` | 1 | 目录 | `hexm/client/gui/controller/chat_group/group_chat_handler.pyc:215`<br>`hexm/client/gui/controller/friend2/friend_chat_handler.pyc:675`<br>`hexm/client/service/ride_interact/ride_interact_service.pyc:1335` |
| B | `chat_del_lastest_chat_person` | 1 | 目录 | `hexm/client/service/friend/friend_service.pyc:165` |
| B | `chat_forbid_bail` | 0 | 目录 | `hexm/client/manager/chat_forbid_manager.pyc:142` |
| B | `chat_group_enter_anonymouse` | 3 | 目录 | `hexm/client/service/chat_group/chat_group_service.pyc:543` |
| B | `chat_report_invalid` | 1 | 目录 | `hexm/client/service/chat/chat_service.pyc:1258` |
| B | `chat_send_message_to_self` | 3 | 目录 | `hexm/client/service/ride_interact/ride_interact_service.pyc:1228` |
| B | `chat_send_monster_ai_event` | 3 | 目录 | `hexm/client/service/battle_npc/battle_npc_service.pyc:47` |
| B | `chuangong_prepare_ready` | 0 | 目录 | `hexm/client/service/mentor/mentor_service.pyc:521` |
| B | `friend_remove_enemy` | 1 | 目录 | `hexm/client/service/friend/friend_service.pyc:122` |
| B | `jieyi_add_team_comment` | 1 | 目录 | `hexm/client/service/jieyi/jieyi_service.pyc:519` |
| B | `jieyi_add_tree_comment` | 2 | 目录 | `hexm/client/service/jieyi/jieyi_service.pyc:565` |
| B | `jieyi_get_team_comment` | 1 | 目录 | `hexm/client/service/jieyi/jieyi_service.pyc:534` |
| B | `jieyi_get_tree_comment` | 2 | 目录 | `hexm/client/service/jieyi/jieyi_service.pyc:538` |
| B | `master_change_nick` | 2 | 目录 | `hexm/client/service/mentor/mentor_service.pyc:283` |
| B | `master_confirm_save_answer` | 1 | 目录 | `hexm/client/service/mentor/mentor_task_handler.pyc:53` |
| B | `meditate_request_sit` | 1 | 目录 | `hexm/client/service/view_spot/view_spot_service.pyc:183,191` |
| B | `meditate_request_stop` | 0 | 目录 | `hexm/client/service/view_spot/view_spot_service.pyc:196` |
| B | `meditate_team_request` | 1 | 目录 | `hexm/client/service/view_spot/view_spot_service.pyc:163` |
| B | `meditate_team_vote` | 1 | 目录 | `hexm/client/service/view_spot/view_spot_service.pyc:211` |
| B | `mentor_attention_someone` | 2 | 目录 | `hexm/client/service/mentor/mentor_service.pyc:306` |
| B | `mentor_check_refresh_ts` | 0 | 目录 | `hexm/client/gui/handler/mentor_handler.pyc:155` |
| B | `mentor_finish_answer` | 1 | 目录 | `hexm/client/service/mentor/mentor_task_handler.pyc:47` |
| B | `message_board_add_message` | 2 | 目录 | `hexm/client/service/message_board/message_board_service.pyc:48,143,158,191,199`<br>`hexm/client/service/vote/vote_service.pyc:123` |
| B | `message_board_dianzan` | 2 | 目录 | `hexm/client/service/message_board/message_board_service.pyc:32,37`<br>`hexm/client/service/vote/vote_service.pyc:139` |
| B | `rpc_huashan_chuangong_get_target_pos` | 0 | 目录 | `hexm/client/service/huashan_chuangong/huashan_chuangong_service.pyc:101` |
| B | `rpc_huashan_chuangong_start_dazuo` | 0 | 目录 | `hexm/client/service/huashan_chuangong/huashan_chuangong_service.pyc:111` |
| B | `rpc_huashan_chuangong_stop_dazuo` | 0 | 目录 | `hexm/client/service/huashan_chuangong/huashan_chuangong_service.pyc:132` |
| B | `rpc_huashan_chuangong_sync_dazuo` | 0 | 目录 | `hexm/client/service/huashan_chuangong/huashan_chuangong_service.pyc:141` |
| B | `school_play_donate` | 2 | 目录 | `hexm/client/service/school_play/school_play_service.pyc:156` |
| B | `school_play_finish_small_game` | 2 | 目录 | `hexm/client/service/school_play/school_play_service.pyc:176` |
| B | `school_play_get_building_data` | 0 | 目录 | `hexm/client/service/school_play/school_play_service.pyc:163` |
| B | `school_play_get_player_rank` | 1 | 目录 | `hexm/client/service/school_play/school_play_service.pyc:173` |
| B | `school_play_get_school_rank` | 0 | 目录 | `hexm/client/service/school_play/school_play_service.pyc:167` |
| B | `school_play_refresh_donate` | 1 | 目录 | `hexm/client/service/school_play/school_play_service.pyc:159` |
| B | `student_confirm_save_answer` | 1 | 目录 | `hexm/client/service/mentor/mentor_task_handler.pyc:50` |

</details>

<details>
<summary>日常、活跃与奖励（20）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| B | `afk_receive_day_reward` | 1 | 目录 | `hexm/client/service/back/back_service.pyc:85` |
| B | `afk_receive_reward` | 1 | 目录 | `hexm/client/service/back/back_service.pyc:81` |
| B | `afk_task_finish_rec_tasks_reward` | 1 | 目录 | `hexm/client/gui/controller/back_new/resident/task.pyc:208` |
| B | `afk_task_finish_resident_token` | 1 | 目录 | `hexm/client/gui/controller/back_new/resident/task.pyc:264` |
| B | `keju_tianshi_collect` | 1 | 目录 | `hexm/client/service/mining/mining.pyc:294` |
| B | `keju_tianshi_fetch_reward_info` | 0 | 目录 | `hexm/client/service/keju/keju_tianshi_handler.pyc:490` |
| B | `offline_work_reward_back_get` | 3 | 目录 | `hexm/client/service/offline_work/offline_work_service.pyc:64` |
| B | `rpc_fetch_coupon_liveness_reward` | 1 | 目录 | `hexm/client/gui/controller/perk/welfare_newperson_fund_util.pyc:58` |
| B | `rpc_get_offline_work_reward` | 1 | 目录 | `hexm/client/service/offline_work/offline_work_service.pyc:57` |
| B | `rpc_keju_dishi_abandon` | 0 | 目录 | `hexm/client/service/keju/keju_dishi_handler.pyc:473` |
| B | `rpc_keju_dishi_allow_navi` | 0 | 目录 | `hexm/client/service/keju/keju_dishi_handler.pyc:465` |
| B | `rpc_keju_dishi_answer_quest` | 2 | 目录 | `hexm/client/service/keju/keju_dishi_handler.pyc:108` |
| B | `rpc_keju_dishi_play_stuff_skill` | 1 | 目录 | `hexm/client/service/keju/keju_dishi_handler.pyc:238,240` |
| B | `rpc_keju_dishi_start_reconfirm` | 0 | 目录 | `hexm/client/service/keju/keju_dishi_handler.pyc:49` |
| B | `rpc_keju_dishi_temporary_exit` | 0 | 目录 | `hexm/client/service/keju/keju_dishi_handler.pyc:477` |
| B | `rpc_keju_dishi_try_to_start` | 0 | 目录 | `hexm/client/service/keju/keju_dishi_handler.pyc:194` |
| B | `rpc_keju_renshi_answer_quest` | 2 | 目录 | `hexm/client/service/keju/keju_renshi_handler.pyc:50` |
| B | `rpc_keju_renshi_fetch_stuff` | 0 | 目录 | `hexm/client/service/keju/keju_renshi_handler.pyc:62` |
| B | `rpc_receive_weekly_rewards_by_money` | 1 | 目录 | `hexm/client/gui/controller/daibi_exchange/daibi_exchange_main.pyc:457`<br>`hexm/client/gui/controller/mingge/character_hero_store.pyc:877`<br>`hexm/client/gui/controller/shop/npc_shop/npc_shop.pyc:1276`<br>`hexm/client/gui/controller/shop/npc_shop/npc_shop_new1.pyc:1163` |
| B | `wanfa_do_event` | 3（0 位、3 关键字） | 目录 | `hexm/client/entity_new/component/wanfa/modules/ans_bl.pyc:45`<br>`hexm/client/entity_new/component/wanfa/modules/ans_js.pyc:41`<br>`hexm/client/entity_new/component/wanfa/modules/bfd_jlz.pyc:43`<br>`hexm/client/entity_new/component/wanfa/modules/bmjs/bmjs_mdh.pyc:60,71`<br>`hexm/client/entity_new/component/wanfa/modules/grab_npc.pyc:115`<br>`hexm/client/entity_new/component/wanfa/modules/hd_hz.pyc:50`<br>`hexm/client/entity_new/component/wanfa/modules/hd_ns.pyc:74`<br>`hexm/client/entity_new/component/wanfa/modules/jqg_fn.pyc:111`<br>`hexm/client/entity_new/component/wanfa/modules/jqg_zwg.pyc:64`<br>`hexm/client/entity_new/component/wanfa/modules/life_death.pyc:79`<br>`hexm/client/entity_new/component/wanfa/modules/lrmc_dingzhuang.pyc:244,248`<br>`hexm/client/entity_new/component/wanfa/modules/qxx_wanfa.pyc:272`<br>`hexm/client/entity_new/component/wanfa/modules/rm_lg.pyc:56`<br>`hexm/client/entity_new/component/wanfa/modules/roll_fight.pyc:77,91`<br>`hexm/client/entity_new/component/wanfa/modules/sword_change.pyc:97,106`<br>`hexm/client/entity_new/component/wanfa/modules/tdm_kbq.pyc:56,58,65,67,72`<br>`hexm/client/entity_new/component/wanfa/modules/throw_boss.pyc:141,174,241`<br>`hexm/client/entity_new/component/wanfa/modules/thy_tny.pyc:42`<br>`hexm/client/entity_new/component/wanfa/modules/tyb_mqm.pyc:55`<br>`hexm/client/entity_new/component/wanfa/modules/tyb_sxh.pyc:201,228,247,262`<br>`hexm/client/entity_new/component/wanfa/modules/wanfa_members/imp_grab_player_walk_and_throw.pyc:308`<br>`hexm/client/entity_new/component/wanfa/modules/wanfa_members/imp_moving_airwall.pyc:179`<br>`hexm/client/entity_new/component/wanfa/modules/wanfa_members/tyb_tgc_car.pyc:234,290,308`<br>`hexm/client/entity_new/component/wanfa/modules/ysy_wanfa.pyc:170,222,296`<br>`hexm/client/entity_new/component/wanfa/modules/yyl_hc.pyc:131,137`<br>`hexm/client/entity_new/component/wanfa/modules/yyl_js.pyc:120,122,126,132,141`<br>`hexm/client/entity_new/component/wanfa/modules/yyl_yxh.pyc:82,162`<br>`hexm/client/service/wanfa/pinjian_service.pyc:18,24` |

</details>

<details>
<summary>背包、合成与交易（49）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| A | `market_end_pub_purchase` | 2 | 前缀 | `hexm/client/service/sale/sale_service_base.pyc:97` |
| A | `market_get_pub_reward` | 1 | 前缀 | `hexm/client/service/sale/sale_service_base.pyc:110` |
| A | `market_pub_purchase` | 4 | 前缀 | `hexm/client/service/sale/sale_service_base.pyc:93` |
| A | `market_pub_sell` | 6 | 前缀 | `hexm/client/service/sale/sale_service_base.pyc:101` |
| A | `npcshop_exchange` | 5 | 目录 | `hexm/client/service/sale/npcshop_service.pyc:267` |
| A | `npcshop_refresh` | 0 | 目录 | `hexm/client/service/sale/npcshop_service.pyc:271` |
| A | `peddler_end_pub_purchase` | 2 | 前缀 | `hexm/client/service/sale/sale_service_base.pyc:97` |
| A | `peddler_get_pub_reward` | 1 | 前缀 | `hexm/client/service/sale/sale_service_base.pyc:110` |
| A | `peddler_pub_purchase` | 4 | 前缀 | `hexm/client/service/sale/sale_service_base.pyc:93` |
| A | `peddler_pub_sell` | 6 | 前缀 | `hexm/client/service/sale/sale_service_base.pyc:101` |
| A | `rpc_exchange_silver_to` | 3 | 逐指令 | `hexm/client/service/money/money_exchange_service.pyc:40` |
| A | `rpc_exchange_stuff2money` | 3 | 目录 | `hexm/client/service/secret_book/secret_book_service.pyc:254` |
| A | `rpc_multi_exchange_stuff2money` | 2 | 目录 | `hexm/client/service/secret_book/secret_book_service.pyc:258` |
| B | `get_auction_bid_info` | 1 | 目录 | `hexm/client/service/auction/auction_service.pyc:573` |
| B | `giftbag_query_giftbag` | 1 | 目录 | `hexm/client/service/gift/gift_bag_service.pyc:25` |
| B | `numerical_plan_apply_one` | 1 | 目录 | `hexm/client/gui/controller/bag_new/plan_set.pyc:354` |
| B | `numerical_plan_unlock_one` | 1 | 目录 | `hexm/client/gui/controller/bag_new/plan_set.pyc:1329` |
| B | `request_send_stuff_item_message` | 2 | 目录 | `hexm/client/service/send_and_get/send_and_get_service.pyc:22` |
| B | `rpc_auto_recycle_stuff` | 2 | 目录 | `hexm/client/gui/controller/bag_new/bag_batch_operate/bag_auto_recycle_float.pyc:166` |
| B | `rpc_change_badge_text` | 2 | 目录 | `hexm/client/gui/controller/bag_new/custom_badge_modify.pyc:115,123` |
| B | `rpc_change_body_type_by_stuff` | 6 | 目录 | `hexm/client/service/school_body_change/body_change.pyc:79` |
| B | `rpc_compound_stuff` | 2 | 目录 | `hexm/client/service/stuff/stuff_service.pyc:1297` |
| B | `rpc_compound_stuff_and_collect` | 2 | 目录 | `hexm/client/service/stuff/stuff_service.pyc:1306` |
| B | `rpc_edit_engrave_word` | 2 | 目录 | `hexm/client/service/stuff/stuff_service.pyc:1820` |
| B | `rpc_formula_synthetic` | 3 | 目录 | `hexm/client/service/stuff/stuff_service.pyc:139` |
| B | `rpc_freedom_synthetic` | 4 | 目录 | `hexm/client/service/stuff/stuff_service.pyc:135` |
| B | `rpc_gadget_trans_from_stuff` | 2 | 目录 | `hexm/client/gui/controller/bag_new/stuff_func.pyc:2253` |
| B | `rpc_get_shop_recommend_price` | 3 | 目录 | `hexm/client/service/sale/sale_service_base.pyc:72` |
| B | `rpc_money_recycle_box_shangwuling_recycle` | 2 | 目录 | `hexm/client/gui/controller/bag_new/stuff_func.pyc:3030` |
| B | `rpc_numerical_plan_set_name` | 2 | 目录 | `hexm/client/gui/controller/bag_new/plan_set.pyc:1351` |
| B | `rpc_onekey_formula_synthetic_one` | 1 | 目录 | `hexm/client/service/stuff/stuff_service.pyc:142` |
| B | `rpc_onekey_formula_synthetic_two` | 3 | 目录 | `hexm/client/service/stuff/stuff_service.pyc:145` |
| B | `rpc_present_send_present` | 6 | 目录 | `hexm/client/gui/controller/email/email_send.pyc:804`<br>`hexm/client/service/present/present_service.pyc:22` |
| B | `rpc_present_stuff2` | 6 | 目录 | `hexm/client/service/send_and_get/send_and_get_service.pyc:33` |
| B | `rpc_put_stuff_to_quick_launch_bar` | 1 | 目录 | `hexm/client/service/battle_grounds/handlers/bag_handler.pyc:36` |
| B | `rpc_send_gift_get_receive_gift_history` | 0 | 目录 | `hexm/client/service/send_gift/send_gift_service.pyc:38` |
| B | `rpc_send_gift_get_send_gift_history` | 0 | 目录 | `hexm/client/service/send_gift/send_gift_service.pyc:34` |
| B | `rpc_send_gift_send_gift` | 5 | 目录 | `hexm/client/service/send_gift/send_gift_service.pyc:30` |
| B | `rpc_shop_buy_ex` | 2 | 目录 | `hexm/client/service/sale/npcshop_service.pyc:260` |
| B | `rpc_shop_try_refresh` | 1 | 目录 | `hexm/client/service/sale/common_shop_service.pyc:22` |
| B | `rpc_shopping_cart_get_daily_cheap_gift` | 0 | 目录 | `hexm/client/service/daily_buy/daily_buy_service.pyc:23` |
| B | `rpc_swap_stuff` | 2 | 目录 | `hexm/client/gui/controller/bag_new/stuff_func.pyc:2188` |
| B | `rpc_tlshop_buy` | 2 | 目录 | `hexm/client/service/sale/time_limit_shop_service.pyc:114` |
| B | `rpc_tlshop_get_process_reward` | 1 | 目录 | `hexm/client/gui/controller/shop/time_limit_shop_new/time_limit_shop_rebate.pyc:116` |
| B | `rpc_tlshop_open` | 1 | 目录 | `hexm/client/gui/controller/shop/time_limit_shop.pyc:362`<br>`hexm/client/service/sale/time_limit_shop_service.pyc:24` |
| B | `rpc_transfer_paimai_stuff` | 2 | 目录 | `hexm/client/gui/controller/bag_new/stuff_func.pyc:914,921` |
| B | `rpc_upgrade_stuff` | 1 | 目录 | `hexm/client/gui/controller/bag_new/stuff_func.pyc:1856` |
| B | `rpc_use_stuff_specific` | 2 | 目录 | `hexm/client/service/rebate_shop/rebate_shop_service.pyc:58`<br>`hexm/client/service/stuff/stuff_service.pyc:1151` |
| B | `send_stuff_item_to_other` | 6 | 目录 | `hexm/client/service/send_and_get/send_and_get_service.pyc:29` |

</details>

<details>
<summary>行当、行商与生活（40）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| B | `identity_confirm_identity` | 1 | 目录 | `hexm/client/service/identity/identity_service.pyc:78` |
| B | `jail_buy_out` | 0 | 目录 | `hexm/client/service/jail/jail_service.pyc:23` |
| B | `jail_caught_into_prison` | 0 | 目录 | `hexm/client/service/jail/jail_service.pyc:34` |
| B | `jail_cheat_guard` | 0 | 目录 | `hexm/client/service/jail/jail_service.pyc:27` |
| B | `jail_load_finish` | 0 | 目录 | `hexm/client/service/jail/jail_service.pyc:40` |
| B | `jail_release_from_offlinework` | 0 | 目录 | `hexm/client/service/jail/jail_service.pyc:47` |
| B | `jail_release_from_prison` | 0 | 目录 | `hexm/client/service/jail/jail_service.pyc:50` |
| B | `jail_release_prison` | 0 | 目录 | `hexm/client/service/jail/jail_service.pyc:37` |
| B | `jail_special_release` | 0 | 目录 | `hexm/client/service/jail/jail_service.pyc:31` |
| B | `jiebiao_choose_beg` | 1 | 目录 | `hexm/client/service/yabiao/yabiao_service.pyc:594` |
| B | `jiebiao_enter_fuben_reply` | 1 | 目录 | `hexm/client/service/yabiao/yabiao_service.pyc:584` |
| B | `jiebiao_tackle_request` | 1 | 目录 | `hexm/client/service/yabiao/yabiao_service.pyc:581` |
| B | `jiebiao_try_jiebiao` | 1 | 目录 | `hexm/client/service/yabiao/yabiao_service.pyc:578` |
| B | `jieyu_apply_help` | 3 | 目录 | `hexm/client/service/jieyu/jieyu_service.pyc:107` |
| B | `jieyu_get_prison_data` | 1 | 目录 | `hexm/client/service/jieyu/jieyu_service.pyc:100` |
| B | `jieyu_get_temp_state` | 0 | 目录 | `hexm/client/service/jieyu/jieyu_service.pyc:128` |
| B | `jieyu_leave` | 0 | 目录 | `hexm/client/service/jieyu/jieyu_service.pyc:110` |
| B | `jieyu_start_collect` | 1 | 目录 | `hexm/client/service/jieyu/jieyu_service.pyc:124` |
| B | `jieyu_start_jieyu` | 1 | 目录 | `hexm/client/service/jieyu/jieyu_service.pyc:104` |
| B | `offline_work_refresh` | 0 | 目录 | `hexm/client/service/offline_work/offline_work_service.pyc:32` |
| B | `offline_work_shishe` | 3 | 目录 | `hexm/client/service/offline_work/offline_work_service.pyc:115` |
| B | `paoshang_baochao_exchange` | 0 | 目录 | `hexm/client/service/xingshang/xingshang_service.pyc:413` |
| B | `paoshang_check_today` | 0 | 目录 | `hexm/client/service/xingshang/xingshang_service.pyc:430` |
| B | `paoshang_drop_baochao` | 0 | 目录 | `hexm/client/service/xingshang/xingshang_service.pyc:424` |
| B | `paoshang_guild_money_exchange` | 0 | 目录 | `hexm/client/service/xingshang/xingshang_service.pyc:410` |
| B | `paoshang_qianliyan_by_goods_id` | 2 | 目录 | `hexm/client/service/xingshang/xingshang_service.pyc:427` |
| B | `rpc_get_finished_offline_work` | 1 | 目录 | `hexm/client/service/offline_work/offline_work_service.pyc:48` |
| B | `rpc_online_work_kidnap` | 2 | 目录 | `hexm/client/service/online_work/online_work_service.pyc:298` |
| B | `rpc_online_work_kidnap_choice` | 1 | 目录 | `hexm/client/service/online_work/online_work_service.pyc:303` |
| B | `rpc_online_work_leave_beg` | 0 | 目录 | `hexm/client/service/online_work/online_work_service.pyc:230` |
| B | `rpc_online_work_rob` | 2 | 目录 | `hexm/client/service/online_work/online_work_service.pyc:289` |
| B | `rpc_online_work_rob_choice` | 1 | 目录 | `hexm/client/service/online_work/online_work_service.pyc:294` |
| B | `rpc_online_work_shishe` | 3 | 目录 | `hexm/client/service/online_work/online_work_service.pyc:236` |
| B | `rpc_online_work_use_stuff` | 1 | 目录 | `hexm/client/gui/controller/bag_new/stuff_func.pyc:2282` |
| B | `rpc_receive_offline_work` | 2 | 目录 | `hexm/client/service/offline_work/offline_work_service.pyc:44` |
| B | `rpc_set_offline_work_config` | 2 | 目录 | `hexm/client/service/offline_work/offline_work_service.pyc:39` |
| B | `yabiao_ask_beg` | 0 | 目录 | `hexm/client/service/yabiao/yabiao_service.pyc:587` |
| B | `yabiao_break_beg` | 0 | 目录 | `hexm/client/service/yabiao/yabiao_service.pyc:591` |
| B | `yabiao_rejoin_team_request` | 1 | 目录 | `hexm/client/service/yabiao/yabiao_service.pyc:598` |
| B | `yabiao_tackle_request` | 1 | 目录 | `hexm/client/service/yabiao/yabiao_service.pyc:538` |

</details>

<details>
<summary>场景、移动与交互（75）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| A | `rpc_end_move` | 0 | 目录 | `hexm/client/entity_new/component/sync/sync_main_player.pyc:100` |
| A | `rpc_enter_sea_dive` | 1 | 逐指令 | `hexm/client/entity_new/component/misc/water_space.pyc:211` |
| A | `rpc_start_move` | 0 | 目录 | `hexm/client/entity_new/component/sync/sync_main_player.pyc:95` |
| B | `action_state_end_action` | 0 | 目录 | `hexm/client/gui/controller/dungeon/right_side_control_buttons.pyc:505`<br>`hexm/client/gui/controller/function_button/clear_buff_panel.pyc:252` |
| B | `attach_action_set_node` | 1 | 目录 | `hexm/client/entity_new/component/attach_action/attach_action_player.pyc:210` |
| B | `boat_pos_shift` | 3 | 目录 | `hexm/client/entity/interact_com/component/boat/interact_com_boat.pyc:168` |
| B | `buff_interact_with` | 2 | 目录 | `hexm/client/gui/controller/interaction/world_interaction_controller.pyc:85` |
| B | `destroy_interactcom_entity` | 1 | 目录 | `hexm/client/service/interact_com/interact_com_service.pyc:192` |
| B | `direct_destroy_interactcom_entity` | 1 | 目录 | `hexm/client/gui/controller/interaction/handler/delicious_dish_handler.pyc:530`<br>`hexm/client/gui/controller/interaction/handler/interact_handler.pyc:1057`<br>`hexm/client/service/bank_gliding/bank_gliding_service.pyc:215,221,234`<br>`hexm/client/service/interact_com/interact_com_service.pyc:539` |
| B | `interactcom_ride_get_all` | 1 | 目录 | `hexm/client/service/mount/mount_service.pyc:367` |
| B | `interactcom_ride_get_space` | 1 | 目录 | `hexm/client/service/mount/mount_service.pyc:370` |
| B | `interactcom_tame_success_and_notify` | 0 | 目录 | `hexm/client/service/mount/mount_service.pyc:203` |
| B | `mount_interact_add` | 3 | 目录 | `hexm/client/service/ride_interact/ride_interact_service.pyc:539` |
| B | `mount_interact_owner_invite` | 3 | 目录 | `hexm/client/service/ride_interact/ride_interact_service.pyc:534` |
| B | `mount_interact_remove` | 2 | 目录 | `hexm/client/service/ride_interact/ride_interact_service.pyc:543` |
| B | `mount_interact_try_add` | 3 | 目录 | `hexm/client/service/ride_interact/ride_interact_service.pyc:525` |
| B | `mount_interact_try_add_reply` | 3 | 目录 | `hexm/client/service/ride_interact/ride_interact_service.pyc:530` |
| B | `mount_speed_up` | 0 | 目录 | `hexm/client/gui/controller/cuju/cuju_skill_panel.pyc:136`<br>`hexm/client/gui/controller/skills/skill_panel_new.pyc:532` |
| B | `multi_mount_detach_request` | 0 | 目录 | `hexm/client/service/mount/mount_service.pyc:537` |
| B | `multi_mount_request_attach_list` | 2 | 目录 | `hexm/client/service/mount/mount_service.pyc:533` |
| B | `navigate_get_pos` | 2（0 位、2 关键字） | 目录 | `hexm/client/entity/mechanism/assassination_bee.pyc:171`<br>`hexm/client/manager/assassin_bee_manager.pyc:84` |
| B | `navigate_get_pos_speed` | 2（0 位、2 关键字） | 目录 | `hexm/client/entity_new/component/state/state_follow.pyc:144` |
| B | `navigate_reset_pos_cd` | 0 | 目录 | `hexm/client/gui/controller/dungeon/quick_menu_float.pyc:717`<br>`hexm/client/util/util.pyc:1951` |
| B | `overstep_check_y` | 0 | 目录 | `hexm/client/manager/world_area_manager.pyc:77` |
| B | `overstep_check_y_highest` | 1 | 目录 | `hexm/client/manager/world_area_manager.pyc:93` |
| B | `reset_player_pos` | 1 | 目录 | `hexm/client/entity_new/component/wanfa/modules/wanfa_members/imp_moving_airwall.pyc:151` |
| B | `rpc_apply_enter_cur_space_new_sep_line` | 1 | 目录 | `hexm/client/net/entities/avatar_members/imp_space.pyc:218` |
| B | `rpc_apply_enter_other_space_sep_line` | 2 | 目录 | `hexm/client/net/entities/avatar_members/imp_space.pyc:227` |
| B | `rpc_attach_action_end` | 0 | 目录 | `hexm/client/service/npc_action/npc_action_service.pyc:53,274` |
| B | `rpc_attach_action_start` | 2 | 目录 | `hexm/client/service/npc_action/npc_action_service.pyc:44` |
| B | `rpc_change_interactcom_stat` | 1 | 目录 | `hexm/client/entity_new/component/state/state_sit_down.pyc:708,723` |
| B | `rpc_fyzb_set_direction` | 1 | 目录 | `hexm/client/service/hook/hook_service.pyc:184` |
| B | `rpc_fyzb_state_change` | 1 | 目录 | `hexm/client/service/jump/jump_service.pyc:209` |
| B | `rpc_glide_state_change` | 1 | 目录 | `hexm/client/entity_new/component/state/state_gliding.pyc:234,284,480` |
| B | `rpc_hook_begin_fly` | 0 | 目录 | `hexm/client/service/hook/hook_service.pyc:164` |
| B | `rpc_hook_begin_throw` | 0 | 目录 | `hexm/client/service/hook/hook_service.pyc:161` |
| B | `rpc_hook_enhance` | 0 | 目录 | `hexm/client/service/hook/hook_service.pyc:176` |
| B | `rpc_ic_abandon_change_ent` | 1 | 目录 | `hexm/client/service/interact_com/interact_com_service.pyc:834` |
| B | `rpc_ic_abandon_change_pick_up` | 0 | 目录 | `hexm/client/service/interact_com/interact_com_service.pyc:832` |
| B | `rpc_interact_bridge` | 2 | 目录 | `hexm/client/gui/controller/interaction/interact_com.pyc:2608` |
| B | `rpc_interactcom_add_interact_finish_buff` | 1 | 目录 | `hexm/client/entity_new/component/state/state_com_interact.pyc:341` |
| B | `rpc_interactcom_boat_accelerate` | 0 | 目录 | `hexm/client/service/interact_com/interact_com_service.pyc:1119` |
| B | `rpc_interactcom_boat_crash_request` | 0 | 目录 | `hexm/client/service/interact_com/interact_com_service.pyc:1366` |
| B | `rpc_interactcom_change_state` | 3 | 目录 | `hexm/client/service/interact_com/interact_com_service.pyc:756` |
| B | `rpc_interactcom_creat_by_cue` | 2<br>3 | 目录 | `hexm/client/entity_new/component/anim/handlers/anim_cue_handler.pyc:2422`<br>或<br>`hexm/client/entity_new/component/anim/handlers/anim_cue_handler.pyc:2412,2420` |
| B | `rpc_interactcom_get_down` | 4 | 目录 | `hexm/client/service/mount/mount_service.pyc:122` |
| B | `rpc_interactcom_get_spaceno_multi` | 1 | 目录 | `hexm/client/gui/controller/small_map/world_map.pyc:460` |
| B | `rpc_interactcom_hit` | 1 | 目录 | `hexm/client/service/interact_com/interact_com_service.pyc:749` |
| B | `rpc_interactcom_pick_up` | 1 | 目录 | `hexm/client/service/interact_com/interact_com_service.pyc:420,716` |
| B | `rpc_interactcom_pick_up_to_stuff` | 0 | 目录 | `hexm/client/service/interact_com/interact_com_service.pyc:838` |
| B | `rpc_interactcom_put_down` | 4 | 目录 | `hexm/client/service/interact_com/interact_com_service.pyc:427,726` |
| B | `rpc_interactcom_put_in` | 5 | 目录 | `hexm/client/service/interact_com/interact_com_service.pyc:444,728` |
| B | `rpc_interactcom_rename` | 3 | 目录 | `hexm/client/service/interact_com/interact_com_service.pyc:791` |
| B | `rpc_interactcom_ride_on` | 1 | 目录 | `hexm/client/service/mount/mount_service.pyc:115` |
| B | `rpc_interactcom_tayin` | 2 | 目录 | `hexm/client/service/interact_com/interact_com_service.pyc:795` |
| B | `rpc_interactcom_try_catch` | 1 | 目录 | `hexm/client/service/mount/mount_service.pyc:302` |
| B | `rpc_interactcom_try_tame` | 1 | 目录 | `hexm/client/service/mount/mount_service.pyc:321` |
| B | `rpc_interactcom_use_stuff` | 2 | 目录 | `hexm/client/gui/controller/bag_new/stuff_func.pyc:1184` |
| B | `rpc_interactom_set_position` | 3 | 目录 | `hexm/client/entity_new/component/anim/handlers/anim_cue_handler.pyc:632` |
| B | `rpc_mount_end_dancing` | 1 | 目录 | `hexm/client/service/ride_interact/ride_interact_service.pyc:688` |
| B | `rpc_mount_end_lie_down` | 1 | 目录 | `hexm/client/service/ride_interact/ride_interact_service.pyc:979` |
| B | `rpc_mount_equip_saddle` | 2 | 目录 | `hexm/client/service/mount/mount_service.pyc:442` |
| B | `rpc_mount_pendant_change` | 3<br>4 | 目录 | `hexm/client/service/mount/mount_service.pyc:631,658`<br>或<br>`hexm/client/service/mount/mount_service.pyc:645` |
| B | `rpc_mount_start_dancing` | 2 | 目录 | `hexm/client/service/ride_interact/ride_interact_service.pyc:647` |
| B | `rpc_mount_start_lie_down` | 2 | 目录 | `hexm/client/service/ride_interact/ride_interact_service.pyc:973` |
| B | `rpc_mount_unequip_saddle` | 2 | 目录 | `hexm/client/service/mount/mount_service.pyc:446` |
| B | `rpc_player_board_boat` | 0 | 目录 | `hexm/client/manager/npc_func.pyc:2022` |
| B | `rpc_ride_fly_down` | 0 | 目录 | `hexm/client/service/ride_fly/ride_fly_service.pyc:103` |
| B | `rpc_ride_fly_up` | 0 | 目录 | `hexm/client/service/ride_fly/ride_fly_service.pyc:100` |
| B | `rpc_set_space_data_zhuli_transport_switch` | 1 | 目录 | `hexm/client/gui/controller/instance_guide/instance_guide_main.pyc:710,717` |
| B | `subspace_back_parent_space` | 0 | 目录 | `hexm/client/manager/npc_func.pyc:982` |
| B | `sync_other_entity_position` | 1 | 目录 | `hexm/client/entity_new/component/sync/sync_worker.pyc:181`<br>`hexm/client/net/entities/avatar_members/imp_ai.pyc:115` |
| B | `tame_horse_tame` | 1 | 目录 | `hexm/client/service/mount/mount_service.pyc:364` |
| B | `teleport_in_same_space` | 1 | 目录 | `hexm/client/net/entities/avatar_members/imp_tele.pyc:70` |
| B | `wanfa_event_exit_space` | 0 | 目录 | `hexm/client/gui/controller/common_page/common_leave_wanfa.pyc:220`<br>`hexm/client/gui/controller/hongxiaodou/hongxiaodou_play.pyc:340` |

</details>

<details>
<summary>外观与角色资料（32）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| B | `account_reset_face_info` | 1 | 目录 | `hexm/client/service/face/face_service.pyc:706` |
| B | `base_change_nickname` | 1 | 目录 | `hexm/client/service/character/character_service.pyc:551` |
| B | `change_nickname` | 1 | 目录 | `hexm/client/net/entities/avatar_members/imp_base.pyc:24` |
| B | `face_info_fetch_data` | 2 | 目录 | `hexm/client/service/face/face_service.pyc:521,523` |
| B | `face_info_load_statue` | 1 | 目录 | `hexm/client/service/face/face_service.pyc:583` |
| B | `face_info_share` | 1 | 目录 | `hexm/client/service/face/face_service.pyc:511,513,713` |
| B | `get_rank_part_list` | 2 | 目录 | `hexm/client/service/rank/rank_service.pyc:67` |
| B | `pull_contribute_taoli_ranklist` | 1 | 目录 | `hexm/client/service/mentor/mentor_service.pyc:608` |
| B | `rpc_delete_default_face_expression` | 0 | 目录 | `hexm/client/service/expression_action_edit/face_expression_service.pyc:857` |
| B | `rpc_dress_equip_view_equip` | 2 | 目录 | `hexm/client/service/equip/equip_service.pyc:515` |
| B | `rpc_dress_set_plan_id` | 1 | 目录 | `hexm/client/service/equip/equip_service.pyc:2363` |
| B | `rpc_dress_view_suit` | 1 | 目录 | `hexm/client/service/equip/equip_service.pyc:891` |
| B | `rpc_equip_view_attach_offset` | 2 | 目录 | `hexm/client/service/equip/equip_service.pyc:2380` |
| B | `rpc_equip_view_collect_reward` | 1 | 目录 | `hexm/client/service/equip/equip_service.pyc:2188` |
| B | `rpc_equip_view_switch_standing` | 1 | 目录 | `hexm/client/service/equip/equip_service.pyc:917` |
| B | `rpc_equips_view_set_view_anim` | 2 | 目录 | `hexm/client/service/equip/equip_service.pyc:1494` |
| B | `rpc_get_rank_by_key` | 2 | 目录 | `hexm/client/gui/controller/damijing/damijing_main.pyc:397`<br>`hexm/client/gui/controller/rank/rank_detail.pyc:305` |
| B | `rpc_get_rank_last_data` | 1 | 目录 | `hexm/client/service/rank/rank_service.pyc:114` |
| B | `rpc_hair_cut_view` | 2 | 目录 | `hexm/client/service/equip/equip_service.pyc:2390` |
| B | `rpc_hair_dyeing_unlock` | 3 | 目录 | `hexm/client/gui/controller/clothes3/cloth_color.pyc:1776` |
| B | `rpc_hair_dyeing_use` | 2 | 目录 | `hexm/client/gui/controller/clothes3/cloth_color.pyc:1572,1610,1793`<br>`hexm/client/gui/controller/clothes3/cloth_wenyang.pyc:628` |
| B | `rpc_makeup_auto_unlock` | 0 | 目录 | `hexm/client/gui/controller/cloth_new/cloth_face_makeup_page.pyc:335`<br>`hexm/client/gui/controller/face2/face_makeup_page.pyc:270` |
| B | `rpc_makeup_buy_plan` | 1 | 目录 | `hexm/client/gui/controller/face2/face_part.pyc:250` |
| B | `rpc_makeup_save_face_info` | 2 | 目录 | `hexm/client/service/face/face_service.pyc:1109,1641` |
| B | `rpc_set_default_face_expression` | 1 | 目录 | `hexm/client/service/expression_action_edit/face_expression_service.pyc:853` |
| B | `rpc_set_hide_sys_msg_personal_channel` | 3 | 目录 | `hexm/client/service/friend/special_follow_service.pyc:284` |
| B | `rpc_set_use_default_face_expression` | 1 | 目录 | `hexm/client/service/expression_action_edit/face_expression_service.pyc:849` |
| B | `rpc_show_dress_view` | 1 | 目录 | `hexm/client/service/equip/equip_service.pyc:1137` |
| B | `rpc_take_off_equip_view_equip` | 1 | 目录 | `hexm/client/service/equip/equip_service.pyc:519` |
| B | `rpc_upgrade_dress_view` | 1 | 目录 | `hexm/client/gui/controller/clothes3/cloth_unlock_float.pyc:705,715`<br>`hexm/client/gui/controller/clothes3/cloth_wenyang_unlock_small_list_item.pyc:359,369` |
| B | `rpc_view_level_up` | 1 | 目录 | `hexm/client/gui/controller/clothes3/cloth_color.pyc:2366` |
| B | `rpc_view_unlock_suit_pattern` | 1 | 目录 | `hexm/client/service/equip/equip_service.pyc:2650` |

</details>

<details>
<summary>七星秘宝（3）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| A | `team_attend_to` | 1 | 目录 | `hexm/client/gui/controller/treasure/treasure_player_float.pyc:60` |
| A | `team_reply_attend` | 2 | 目录 | `hexm/client/service/team/team_nav_service.pyc:14,18` |
| A | `team_request_attend` | 1 | 目录 | `hexm/client/gui/controller/treasure/treasure_player_float.pyc:64` |

</details>

<details>
<summary>角色选择与离线入口（4）</summary>

| 优先级 | C2S 名称 | 参数个数 | 依据 | 调用模块与行号 |
|---|---|---|---|---|
| B | `fetch_used_names` | 0 | 目录 | `hexm/client/service/login/login_service.pyc:932` |
| B | `get_chat_face_info` | 0 | 目录 | `hexm/client/service/login/login_service.pyc:888` |
| B | `get_chat_nickname` | 0 | 目录 | `hexm/client/service/login/login_service.pyc:883` |
| B | `set_chat_nickname` | 1 | 目录 | `hexm/client/service/login/login_service.pyc:899` |

</details>

## 五、未计入核心差集的项目

### 仍需验证的依赖

下列 29 张场景表在规划后缀内且非空，但本轮只定位到编辑器常量、测试点或非本场景的加载模式。不能由此推断每张都在运行时读取，单列待验。`dynamic_airwall` 可查 `hexm/common/consts/editor_consts.pyc:43` 的模板。`dialog` 可查 `hexm/client/gui/controller/chat/dungeon_small_dialog_panel.pyc:250` 的测试分支。

<details>
<summary>待验证的场景表（29）</summary>

| 模块 | 表名 | 来源 | 键型 | 行数 |
|---|---|---|---|---|
| 主线场景 | `spaces.s7.dynamic_airwall` | `bin_table` | `int` | 4 |
| 主线场景 | `spaces.s10.dynamic_airwall` | `bin_table` | `int` | 1 |
| 主线场景 | `spaces.s11.dynamic_airwall` | `bin_table` | `int` | 1 |
| 主线场景 | `spaces.s17.dynamic_airwall` | `bin_table` | `int` | 6 |
| 主线场景 | `spaces.s30.dialog` | `bin_table` | `int` | 2 |
| 主线场景 | `spaces.s37.dialog` | `bin_table` | `int` | 2 |
| 训练木桩场景 | `spaces.s810.dynamic_airwall` | `bin_table` | `int` | 1 |
| 训练木桩场景 | `spaces.s811.dynamic_airwall` | `bin_table` | `int` | 6 |
| 训练木桩场景 | `spaces.s814.dynamic_airwall` | `bin_table` | `int` | 1 |
| 帮派试炼场景 | `spaces.s1070.dynamic_airwall` | `bin_table` | `int` | 4 |
| 主线场景 | `spaces.s4902.dialog` | `bin_table` | `int` | 3 |
| 主线场景 | `spaces.s4902.dynamic_airwall` | `bin_table` | `int` | 1 |
| 主线场景 | `spaces.s4903.dialog` | `bin_table` | `int` | 2 |
| 主线场景 | `spaces.s4903.dynamic_airwall` | `bin_table` | `int` | 1 |
| 主线场景 | `spaces.s15201.dynamic_airwall` | `bin_table` | `int` | 4 |
| 主线场景 | `spaces.s15204.dynamic_airwall` | `bin_table` | `int` | 4 |
| 主线场景 | `spaces.s15206.dynamic_airwall` | `bin_table` | `int` | 4 |
| 主线场景 | `spaces.s15207.dynamic_airwall` | `bin_table` | `int` | 4 |
| 主线场景 | `spaces.s15208.dynamic_airwall` | `bin_table` | `int` | 1 |
| 主线场景 | `spaces.s15209.dynamic_airwall` | `bin_table` | `int` | 4 |
| 主线场景 | `spaces.s15210.dynamic_airwall` | `bin_table` | `int` | 4 |
| 主线场景 | `spaces.s15211.dynamic_airwall` | `bin_table` | `int` | 4 |
| 主线场景 | `spaces.s15212.dynamic_airwall` | `bin_table` | `int` | 4 |
| 主线场景 | `spaces.s15214.dynamic_airwall` | `bin_table` | `int` | 4 |
| 主线场景 | `spaces.s15218.dynamic_airwall` | `bin_table` | `int` | 4 |
| 主线场景 | `spaces.s19287.dynamic_airwall` | `bin_table` | `int` | 7 |
| 主线场景 | `spaces.s19326.dialog` | `bin_table` | `int` | 2 |
| 主线场景 | `spaces.s22004.dynamic_airwall` | `bin_table` | `int` | 1 |
| 战场与剑冢场景 | `spaces.s24001.dynamic_airwall` | `bin_table` | `int` | 23 |

</details>

以下客户端读点在二进制表、脚本表与模块扩展中均无同名实体。可能属于派生索引、别名或版本遗留。没有伪造来源、行数或键型，也未加进未锁表总数。

<details>
<summary>需追查加载器的读点（22）</summary>

| 标识符 | 定位点 |
|---|---|
| `achievement_buff_cond` | `hexm/common/datam_misc.pyc:461` |
| `buff_reduction` | `hexm/common/property_define/common_prop/buff_reduction.pyc:30,73` |
| `collection_book_stuffs` | `hexm/common/property_define/avatar/liandong_collection.pyc:72` |
| `commonshop_items` | `hexm/client/service/sale/common_shop_service.pyc:52`<br>`hexm/common/datam_misc.pyc:479,503` |
| `commonshop_type_items` | `hexm/client/service/sale/common_shop_service.pyc:34` |
| `commonshop_types` | `hexm/client/gui/controller/shop/common_shop.pyc:110`<br>`hexm/client/service/sale/common_shop_service.pyc:93`<br>`hexm/common/datam_misc.pyc:474` |
| `damage_stat_merge` | `hexm/common/consts/damage_stat_consts.pyc:118` |
| `damage_stat_merge_buff` | `hexm/common/consts/damage_stat_consts.pyc:116` |
| `damage_stat_merge_mf` | `hexm/common/consts/damage_stat_consts.pyc:129` |
| `damage_stat_merge_ori` | `hexm/common/consts/damage_stat_consts.pyc:123` |
| `drop_limit` | `hexm/common/datam_misc.pyc:402,408` |
| `drop_limit_no2group` | `hexm/common/datam_misc.pyc:400,406` |
| `dungeon_roll_cond` | `hexm/common/reward_pack/dungeon_reward.pyc:351` |
| `dungeon_roll_req` | `hexm/common/reward_pack/dungeon_reward.pyc:386` |
| `dungeon_roll_rewards` | `hexm/common/reward_pack/reward_misc.pyc:73` |
| `dungeon_roll_rewards_switch` | `hexm/common/reward_pack/reward_misc.pyc:67` |
| `guild_battle2_mingxin` | `hexm/common/property_define/avatar/guild.pyc:184` |
| `guild_force_battle_score` | `hexm/common/property_define/avatar/guild.pyc:4060,4062` |
| `guild_force_guest_auto_upgrade` | `hexm/common/property_define/avatar/guild.pyc:3017,3020` |
| `guild_monster_auction_stuff` | `hexm/common/guild_components/imp_guild_baoku.pyc:49` |
| `xingshang_inventory` | `hexm/client/gui/controller/business/business_buy.pyc:572` |
| `zongmen_tasks` | `hexm/client/service/zongmen/handlers/zongmen_task_handler.pyc:32` |

</details>

另有 5 个状态机模块引用运行时 `__file__`，字节码已扫描，未当作静态表求值成功。涉及 `ai_data.boss_baguapan_fsm`、`ai_data.faceroll_fsm`、`ai_data.lingyin_insane_fsm`、`ai_data.player_insane_fsm`、`ai_data.player_runaway_fsm`。其他没有可复原常量的动态转发、纯服务端依赖、服务器下发后才生成的路径和未覆盖活动枝节，不能据本报告判定为零遗漏。一般场景模板只证明可加载，不能证明客户端一定走到每一行。

### P13 只做入口提示与安全拒绝

下列名称来自已复查的停工模块或专属调用前缀，作为入口排查清单，合计 652 个，已排除在核心计数之外。按入口控制显示、给出不可用提示，确认不扣除物品或货币、不发奖励、不建立空房间。这里不建议逐项复刻玩法，也没有启动实现。天慕雅苑缺少可单独确认的同名调用前缀，以实际入口查证，不靠音译造名称。

旧日志的 22 类请求中，仍未注册的是 `homeworld_get_tourist_site_with_tag`，`hexm/client/service/homeland/homeland_service.pyc:5004`，业务参数 1。按宅邸停工处置。另两项 `rpc_check_cross_pvp_rank` 和 `rpc_jieyuan_enter_dead` 已有本地处理或拒绝路径，不能作为完整跨服或侠缘实测通过。

<details>
<summary>宅邸、家园及装修（364）</summary>

`_homeworld_apply_saved_model`、`avatar_dianzan_homeworld_fish`、`band_task_end_play`、`band_task_start_play`、`big_home_auction_offer_price`、`big_home_get_all_auction_max_price`、`big_home_get_auction_prices`、`big_home_get_lottery_register_info`、`big_home_lottery_register`、`big_home_lottery_team_register`、`big_home_lottery_unregister`、`big_home_make_appoint`

`big_home_pay_auction_house`、`big_home_pay_lottery_estate`、`big_home_recycle_house`、`big_home_register_auction_info`、`big_home_sale_consult`、`big_home_sell_auction_house`、`big_home_unregister_auction_info`、`breed_select_koi`、`collection_progress_set_home_bgm`、`common_vote_join_vote`、`common_vote_publish_vote`、`get_famous_npc_info`

`home2022_change_estate_name`、`home2022_change_estate_welcome_str`、`home2022_couple_merge_ground`、`home2022_enter_space_region`、`home2022_friend_accept_request`、`home2022_friend_add_friend_to_home`、`home2022_friend_remove_request`、`home2022_friend_set_score_rule`、`home2022_get_estate_space_infos`、`home2022_get_master_space_info`、`home2022_leave_space_region`、`home2022_union_accept_invitation`

`home2022_union_send_invitation`、`homeland_adjust_dye_plan`、`homeland_delete_dye_plan`、`homeland_save_dye_plan`、`homeland_use_dye_plan`、`homeworld_add_free_pet_food`、`homeworld_add_friend_to_home`、`homeworld_apply_model`、`homeworld_assign_npc_task`、`homeworld_auction_bid`、`homeworld_bag_buy_gadget`、`homeworld_buy_model`

`homeworld_cancel_npc_task`、`homeworld_censer_burn`、`homeworld_censer_compose_formula`、`homeworld_censer_compose_free`、`homeworld_censer_plug`、`homeworld_change_editor`、`homeworld_change_estate_badge`、`homeworld_change_estate_banner`、`homeworld_change_estate_name`、`homeworld_change_gadget`、`homeworld_change_home_name`、`homeworld_check_item`

`homeworld_community_levelup`、`homeworld_confirm_invitation`、`homeworld_convert_gadget_to_stuff`、`homeworld_del_item`、`homeworld_del_items_batch`、`homeworld_dismantle_item`、`homeworld_dismiss_npc`、`homeworld_enter_community_house_preview`、`homeworld_enter_community_space`、`homeworld_enter_space`、`homeworld_feed_npc`、`homeworld_fetch_avatars`

`homeworld_fish_add_food`、`homeworld_fish_arrange`、`homeworld_fish_fetch`、`homeworld_fish_move_position`、`homeworld_fish_set_bling`、`homeworld_fish_start_ai`、`homeworld_fish_stop_ai`、`homeworld_flaunt_add_welcome_gift`、`homeworld_flaunt_get_daily_reward`、`homeworld_flaunt_get_welcome_gift_check`、`homeworld_flaunt_refresh_visit_list`、`homeworld_force_del_items_batch`

`homeworld_free_pet_add_baby`、`homeworld_free_pet_fetch_baby`、`homeworld_free_pet_free_baby`、`homeworld_get_all_party_info`、`homeworld_get_auction_state`、`homeworld_get_can_reserve_public_party_ids`、`homeworld_get_classify_public_party_info`、`homeworld_get_estate_brief`、`homeworld_get_estate_brief_by_index`、`homeworld_get_estate_brief_by_no`、`homeworld_get_estate_house_info`、`homeworld_get_estate_info`

`homeworld_get_estate_info_by_no`、`homeworld_get_estate_info_with_hostnum`、`homeworld_get_hosting_public_party_ids`、`homeworld_get_next_auction_info`、`homeworld_get_other_home_info`、`homeworld_get_public_party_info`、`homeworld_get_reservation_party`、`homeworld_get_top_bids`、`homeworld_get_tourist_site_with_tag`、`homeworld_giveup_invitation`、`homeworld_hefu_conflict_choose_result`、`homeworld_invite_npc`

`homeworld_kick_someone`、`homeworld_lock_estate`、`homeworld_make_npc_unplaced`、`homeworld_model_modify_name`、`homeworld_model_unlock_one_slot`、`homeworld_modify_huasha`、`homeworld_modify_huasha_batch`、`homeworld_move_home_between_estates`、`homeworld_move_item`、`homeworld_move_item_batch`、`homeworld_move_npc_position`、`homeworld_npc_butler_task_add_money`

`homeworld_npc_xiuli_task_add_money`、`homeworld_pay_rent`、`homeworld_pet_add_baby`、`homeworld_pet_add_food`、`homeworld_pet_add_mount`、`homeworld_pet_fetch_baby`、`homeworld_pet_fetch_mount`、`homeworld_pet_free_baby`、`homeworld_pet_refresh_progress`、`homeworld_place_npc_at_home`、`homeworld_recall_all_in_current_home`、`homeworld_recall_gadget_request`

`homeworld_remove_friend_to_home`、`homeworld_remove_self_from_friends`、`homeworld_repair_item`、`homeworld_repair_items_batch`、`homeworld_save_self_model`、`homeworld_set_access_right`、`homeworld_set_barren`、`homeworld_set_footprint`、`homeworld_set_gadget_id_effects_visible`、`homeworld_set_gadget_no_effects_visible`、`homeworld_set_ground_brush`、`homeworld_set_primary`

`homeworld_set_season_switch`、`homeworld_set_wall_paint`、`homeworld_set_water_region`、`homeworld_steal_succeed`、`homeworld_submit_items_to_npc`、`homeworld_swap_space`、`homeworld_take_item`、`homeworld_theme_control_panel_gadget_set`、`homeworld_theme_control_panel_permission_add_player`、`homeworld_theme_control_panel_permission_remove_player`、`homeworld_theme_control_panel_permission_set`、`homeworld_theme_control_panel_permission_sync`

`homeworld_theme_control_panel_sync_light_data`、`homeworld_theme_get_gadget_setting_data`、`homeworld_toy_interactive_begin`、`homeworld_toy_interactive_end`、`homeworld_transfer_house_to_sell`、`homeworld_transfer_house_to_system`、`homeworld_try_cancel_party`、`homeworld_try_cancel_reserve_party`、`homeworld_try_change_guest_val`、`homeworld_try_delay_hosting_party`、`homeworld_try_end_hosting_party`、`homeworld_try_explore_party_box`

`homeworld_try_hold_party`、`homeworld_try_modify_party`、`homeworld_try_reservation_party`、`homeworld_try_set_share_val`、`homeworld_unlock_ground_brusher`、`homeworld_unlock_ground_brusher_batch`、`homeworld_use_owner_stuff_to_add`、`homeworld_use_stuff_to_add`、`homeworld_use_stuff_to_add_batch`、`homeworld_use_thief_item`、`homeworld_wall_paint_delete`、`homeworld_wall_paint_unlock`

`hongbao_request_bw_home_estate_send`、`hw_4_contest_enroll`、`hw_4_contest_get_random_decorates`、`hw_4_contest_get_range_decorates`、`hw_4_contest_get_rank`、`hw_4_contest_get_vote_num`、`hw_4_contest_vote`、`hw_change_hosting_party_kv`、`hw_contest_cast_vote`、`hw_contest_change_desc`、`hw_contest_enough_time_in_home`、`hw_contest_enroll`

`hw_contest_renew_enroll`、`hw_contest_request_recv_vote_reward`、`hw_contest_request_send_vote_reward`、`hw_party_box_batch_change`、`hw_party_box_fetch_all`、`hw_party_get_box_all`、`hw_xiayuan_ack_share_house`、`hw_xiayuan_cancel_dismiss_contract`、`hw_xiayuan_cancel_forbid_enter`、`hw_xiayuan_confirm_contract`、`hw_xiayuan_contract_ack_signature`、`hw_xiayuan_contract_send_signature`

`hw_xiayuan_forbid_other_enter`、`hw_xiayuan_request_dismiss_contract_single`、`hw_xiayuan_request_other_gadget_count`、`hw_xiayuan_request_share_house`、`hw_xiayuan_send_contract_confirm_tonggao`、`hwt_activity_cancel_collection`、`hwt_activity_collect`、`hwt_agree_an_activity_invitation`、`hwt_try_join_an_activity`、`interact_com_read_red_dot_notification`、`koi_breed_cancel_prepare`、`koi_breed_close`

`koi_breed_open`、`koi_breed_prepare`、`koi_breed_select_stuff`、`koi_breed_single_or_double`、`koi_invite_breed`、`koi_reply_breed_invite`、`message_board_add_home_announcement`、`message_board_add_home_message`、`message_board_get_home_msg`、`message_board_like_home`、`message_board_update_home_msg`、`npc_tanqin_finish_one`

`npcshop_estate_refresh`、`pet_npc_set_can_destroy`、`rpc_apply_enter_cs_rp_activity_space`、`rpc_dashang`、`rpc_dream_request_doodle`、`rpc_estate_shop_buy`、`rpc_estate_shop_get_all`、`rpc_estate_shop_refresh`、`rpc_get_dj_station_channel_token`、`rpc_get_special_npc_info`、`rpc_guild_home_world_apply_enter_home_world_space`、`rpc_guild_home_world_cancel_produce_resource`

`rpc_guild_home_world_change_resource`、`rpc_guild_home_world_produce_resource`、`rpc_guild_home_world_speed_up_create_building`、`rpc_guild_home_world_speed_up_produce_resource`、`rpc_guild_home_world_start_offline_work`、`rpc_guild_home_world_try_create_building`、`rpc_guild_home_world_try_create_wasteland`、`rpc_guild_home_world_try_move_building`、`rpc_guild_home_world_try_rebuild_building`、`rpc_guild_home_world_try_recycle_building`、`rpc_guild_home_world_try_upgrade_building`、`rpc_harvest_all_farm_products`

`rpc_harvest_farm_production`、`rpc_home2022_attrs_clean`、`rpc_home2022_estate_check_in`、`rpc_home2022_estate_get_owners_info`、`rpc_home2022_estate_move_house`、`rpc_home_delegate_get_buchang_reward`、`rpc_homeland_accept_qiuqian`、`rpc_homeland_adjust_qiuqian`、`rpc_homeland_control_qiuqian`、`rpc_homeland_push_qiuqian_add`、`rpc_homeworld_avatar_watch_visitors`、`rpc_homeworld_bank_clear_up_bag`

`rpc_homeworld_bank_expand_capacity`、`rpc_homeworld_bank_fetch_items`、`rpc_homeworld_bank_fetch_one_item`、`rpc_homeworld_bank_move_all_to_garbage`、`rpc_homeworld_bank_move_item_to_garbage`、`rpc_homeworld_bank_store_all_item`、`rpc_homeworld_bank_store_one_item`、`rpc_homeworld_bank_temp_bag_to_homeworld_bank`、`rpc_homeworld_bank_unexpand_capacity`、`rpc_homeworld_buy_plan_lack_gadget`、`rpc_homeworld_copy_yuepu`、`rpc_homeworld_decorate_apply_bought_plan`

`rpc_homeworld_decorate_apply_own_plan`、`rpc_homeworld_decorate_buy_plan`、`rpc_homeworld_decorate_dashang_plan`、`rpc_homeworld_decorate_get_bought_plan_brush_ids`、`rpc_homeworld_decorate_remove_bought_plan`、`rpc_homeworld_event_fetch`、`rpc_homeworld_fish_change_name`、`rpc_homeworld_fish_destroy_fish`、`rpc_homeworld_fish_expand_fish_capacity`、`rpc_homeworld_fish_feed_all_fish`、`rpc_homeworld_fish_free_fish`、`rpc_homeworld_fish_get_db_data`

`rpc_homeworld_fish_get_praise_count`、`rpc_homeworld_fish_sell_fish`、`rpc_homeworld_garbage_fetch_all_items`、`rpc_homeworld_garbage_fetch_one_item`、`rpc_homeworld_level_up`、`rpc_homeworld_model_house_get_fuying_value`、`rpc_homeworld_model_house_get_gift_record`、`rpc_homeworld_model_house_get_ranking`、`rpc_homeworld_model_house_hit_hot_dot`、`rpc_homeworld_play_instrument_state_change`、`rpc_homeworld_play_piano`、`rpc_homeworld_save_yuepu`

`rpc_homeworld_theme_DJ_music_delete`、`rpc_homeworld_theme_DJ_music_upload_to_uwsgi`、`rpc_homeworld_theme_DJ_sit_down`、`rpc_homeworld_theme_DJ_stand_up`、`rpc_homeworld_theme_DJ_update_music`、`rpc_homeworld_theme_bar_line_up_exit`、`rpc_homeworld_theme_bar_line_up_join`、`rpc_homeworld_theme_broadcast_dj_operation`、`rpc_homeworld_theme_drink`、`rpc_homeworld_theme_drink_give_up`、`rpc_homeworld_theme_wine_buy`、`rpc_hwt_activity_announcement_set`

`rpc_hwt_activity_topic_set`、`rpc_hwt_activity_vote_one_vote`、`rpc_hwt_activity_vote_start`、`rpc_hwt_add_tag`、`rpc_hwt_arena_new_action_over`、`rpc_hwt_arena_new_damage`、`rpc_hwt_arena_new_join`、`rpc_hwt_arena_new_leave`、`rpc_hwt_billboard_change_player_state`、`rpc_hwt_billboard_occupy`、`rpc_hwt_billboard_place`、`rpc_hwt_daka`

`rpc_hwt_delete_new_message_red`、`rpc_hwt_dj_music_change_name`、`rpc_hwt_dj_music_exchange_index`、`rpc_hwt_dj_music_playlist_add`、`rpc_hwt_dj_music_playlist_remove`、`rpc_hwt_get_collection_invitation`、`rpc_hwt_home_showed`、`rpc_hwt_pay_for_home`、`rpc_hwt_try_cancel_activity`、`rpc_hwt_try_reserve_activity`、`rpc_hwt_update`、`rpc_interactcom_farm_corral_op_batch`

`rpc_interactcom_farm_land_op_batch`、`rpc_interactcom_farm_preset`、`rpc_interactcom_farm_preset_batch`、`rpc_interactcom_farm_produce`、`rpc_lbs_accept_friend`、`rpc_lbs_apply_friend`、`rpc_lbs_refuse_friend_application`、`rpc_lbs_remove_friend`、`rpc_pay_for_hwt_activity`、`rpc_pinjian_try_add_exp_by_money`、`rpc_pinjian_try_answer`、`rpc_pinjian_try_create_pinjian_space`

`rpc_pinjian_try_enter_space`、`rpc_pinjian_try_leave_space`、`rpc_recieve_model_weekly_reward`、`rpc_select_mengjing`、`rpc_workshop_produce_accelerate`、`rpc_workshop_unlock_box`、`send_reward_in_koi_lucky_activity`、`set_badge_choice`、`try_finish_ordersn`、`try_get_farm_ground_main_info`、`try_get_finished_ordersn_history`、`try_kick_out_ordersn`

`wall_paint_comment`、`wall_painting_edit`、`wall_painting_rename`、`world_koi_npc_interact`

</details>

<details>
<summary>宠物（46）</summary>

`change_realpet_chenwei`、`change_realpet_name`、`create_pet_npc`、`create_pet_npc_with_ts`、`destroy_pet_npc`、`destroy_realpet`、`expand_realpet_capacity`、`free_realpet`、`pet_add_exp_use_stuff`、`pet_combat_skill_button_click`、`pet_favor_add_favor_use_stuff`、`pet_interaction_begin`

`pet_interaction_begin_by_mate`、`pet_interaction_end`、`pet_interaction_end_by_mate`、`pet_interaction_pause`、`pet_interaction_pause_by_mate`、`pet_mood_add_mood_use_stuff`、`pet_satisfy_add_satisfy_use_stuff`、`pet_send_ai_event`、`pet_switch_mate`、`realpet_battle_accept_challenge`、`realpet_battle_accept_invite`、`realpet_battle_cancel`

`realpet_battle_cancel_prepare`、`realpet_battle_challenge`、`realpet_battle_close`、`realpet_battle_fail`、`realpet_battle_invite`、`realpet_battle_prepare`、`realpet_battle_refuse_invite`、`realpet_battle_select`、`realpet_breed_cancel_prepare`、`realpet_breed_close`、`realpet_breed_open`、`realpet_breed_prepare`

`realpet_breed_select_pet`、`realpet_breed_select_stuff`、`realpet_invite_breed`、`realpet_reply_breed_invite`、`rpc_pet_start_ai`、`rpc_pet_stop_ai`、`set_pet_name`、`summon_realpet`、`treasure_single_start_pet_mine`、`treasure_single_summon_pet`

</details>

<details>
<summary>乐坊及乐器（34）</summary>

`band_abort_road_show`、`band_begin_road_show`、`band_composition_cancel`、`band_composition_change_record_state`、`band_composition_finish`、`band_composition_make_song_publish`、`band_create_team`、`band_demise_leader`、`band_enter_music_mode`、`band_exit_watch_road_show`、`band_finish_road_show`、`band_invite`

`band_invite_other_player`、`band_invite_vote_reply`、`band_join_road_show`、`band_kick_player`、`band_modify_team_name`、`band_quit`、`band_rm_manager`、`band_set_badge`、`band_set_manager`、`band_task_get_task_by_no`、`band_unset_badge`、`band_use_badge`

`band_vote_reply`、`band_watch_road_show`、`rpc_band_del_fans_title`、`rpc_band_equip_fans_title`、`rpc_band_get_fans_title`、`rpc_band_get_week_reward`、`rpc_band_level_up`、`rpc_band_set_fans_title`、`rpc_dashang_band_send_gift`、`rpc_get_band_task_reward_flag`

</details>

<details>
<summary>侠缘休闲（61）</summary>

`action_state_reply_agree`、`action_state_reply_disagree`、`action_state_stop_action`、`jiayuan_pray_drop_pid`、`jieyuan_fake_decouple_confirm`、`jieyuan_pray_do_pray`、`jieyuan_pray_do_search`、`jieyuan_pray_real_name_confirm`、`jieyuan_pray_remove_task`、`rpc_answer_leader_to_rent_xy_space`、`rpc_ask_member_to_rent_xy_space`、`rpc_couple_jump_p3_waiting_accept`

`rpc_couple_jump_report_anim_parameters`、`rpc_couple_jump_report_pos`、`rpc_couple_jump_report_stage`、`rpc_couple_jump_start_jump`、`rpc_couple_jump_stop_jump`、`rpc_couple_jump_try_enter_p4`、`rpc_couple_member_to_jump_falling`、`rpc_couple_ready_end`、`rpc_do_invite_couple_sitdown`、`rpc_interactcom_collect_one_interactcom`、`rpc_interactcom_fire_all_fireworks`、`rpc_interactcom_set_diy_flower`

`rpc_rent_xy_party_space`、`rpc_xy_double_instance_has_jade_pendant`、`rpc_xy_double_instance_npc_dialog_over`、`rpc_xy_double_instance_push_gate`、`rpc_xy_double_instance_remove_jade_pendant`、`rpc_xy_double_instance_reply_adventure`、`rpc_xy_double_instance_reunion`、`rpc_xy_double_instance_switch_forbidden`、`rpc_xy_double_instance_tree_dialog`、`rpc_xy_double_instance_trigger_adventure`、`rpc_xy_parade_book_parade`、`rpc_xy_parade_create_box`

`rpc_xy_parade_detach_vehicle`、`rpc_xy_parade_get_current_parade`、`rpc_xy_parade_get_parade_datetime`、`rpc_xy_parade_mount_vehicle`、`rpc_xy_parade_rebook_parade`、`rpc_xy_party_buy_gadget`、`rpc_xy_party_clear_notified_receive_gift`、`rpc_xy_party_get_title_stuff`、`rpc_xy_party_put_title_stuff`、`rpc_xy_party_recall_title_stuff`、`rpc_xy_party_receive_gift`、`rpc_xy_party_send_invitations`

`rpc_xy_party_update_invitation_msg`、`rpc_xy_party_update_title_stuff`、`rpc_xy_party_use_gift`、`rpc_xy_party_use_title_stuff`、`rpc_xy_party_write_invitation_msg`、`rpc_xy_party_write_title_stuff`、`rpc_xy_tour_buy_ticket`、`rpc_xy_tour_enter_public_space`、`rpc_xy_tour_pre_entering_space`、`rpc_xy_tour_start_to_vote`、`rpc_xy_tour_unlock_space_forever`、`rpc_xy_tour_use_experience_coupon`

`rpc_xy_tour_vote`

</details>

<details>
<summary>停工休闲玩法（147）</summary>

`chat_dec_tavern_personal_unread_num`、`chat_get_tavern_personal_chat_history`、`flute_add_chuixue_buff`、`flute_remove_chuixue_buff`、`mahjong_do_event`、`mahjong_get_one_new_tile`、`mahjong_move_tile`、`pageant_answer`、`pageant_final_borrow`、`pageant_final_cancel_prepared`、`pageant_final_change`、`pageant_final_fireworkds`

`pageant_final_help`、`pageant_final_lend`、`pageant_final_prepared`、`pageant_final_reward_box`、`pageant_final_vote`、`pageant_get_space_no`、`pageant_pass_borrow`、`pageant_pass_challenge`、`pageant_pass_done`、`pageant_pass_dress_on_off`、`pageant_pass_fetch_task`、`pageant_pass_init`

`pageant_pass_lend`、`pageant_pass_reward`、`pageant_qte_add`、`pageant_qte_effect`、`pageant_spacetator_in_space`、`pageant_wait_and_hit_buff`、`pagent_final_fireworkds_reward_receive`、`reversi_apply_join_game`、`reversi_apply_move`、`reversi_enter_npc_space`、`reversi_get_chessboard`、`reversi_give_in`

`reversi_notify_invite_game`、`reversi_publish_invite_msg`、`rpc_add_adore_value`、`rpc_answer_question_in_whorehouse`、`rpc_answer_question_in_whorehouse_festival`、`rpc_bear_match_drink`、`rpc_bear_match_start_game`、`rpc_bear_set_points`、`rpc_bet_bear_match`、`rpc_cock_fight_giveup`、`rpc_cock_fight_over`、`rpc_doujiu_invite_sb`

`rpc_doujiu_leave_desk`、`rpc_doujiu_process_invite`、`rpc_fetch_bear_from_npc`、`rpc_fetch_bear_from_npc_for_doujiu`、`rpc_fruit_ninja_end`、`rpc_fruit_ninja_game_start`、`rpc_fruit_ninja_start`、`rpc_get_bear_after_commit_story`、`rpc_get_tavern_channel_token`、`rpc_guild_hotpot_add_food`、`rpc_guild_hotpot_began`、`rpc_guild_hotpot_cancel_ready`

`rpc_guild_hotpot_fan`、`rpc_guild_hotpot_leave_table`、`rpc_guild_hotpot_obtain_foods`、`rpc_guild_hotpot_place_seasoning`、`rpc_guild_hotpot_ready`、`rpc_guild_hotpot_take_back_seasoning`、`rpc_guild_hotpot_take_food`、`rpc_guild_money_tree_get_lottery_reward`、`rpc_guild_money_tree_lottery`、`rpc_guild_money_tree_modify_context`、`rpc_guild_open_money_tree`、`rpc_hide_seek_abandon`

`rpc_hide_seek_leave_space`、`rpc_hide_seek_start_match`、`rpc_hide_seek_stop_match`、`rpc_hide_seek_use_sneer`、`rpc_invite_cock_fight`、`rpc_invite_join_desk`、`rpc_join_bear_match`、`rpc_lagnrensha_guanzhan_history`、`rpc_mahjong_exchange_npc_mahjong`、`rpc_mahjong_share_mahjong`、`rpc_match_bear_process`、`rpc_pageant_recommend`

`rpc_pageant_reward`、`rpc_pageant_score`、`rpc_pageant_upload`、`rpc_pageant_vote`、`rpc_pinjiu_desk_sit_down`、`rpc_pinjiu_drink`、`rpc_pinjiu_kick`、`rpc_pinjiu_leave_desk`、`rpc_pinjiu_punish`、`rpc_pinjiu_roll`、`rpc_player_start_bear_match`、`rpc_player_use_pinjiu_desk`

`rpc_process_invite_join_desk`、`rpc_process_request_join_desk`、`rpc_provide_bear_match_stuff`、`rpc_provide_pinjiu_stuff`、`rpc_request_enter_whorehouse`、`rpc_request_join_desk`、`rpc_response_cock_fight`、`rpc_rm_bear_for_story`、`rpc_send_cock_fight_invite`、`rpc_send_skill_info`、`rpc_set_champion_name`、`rpc_set_doujiu_auto`

`rpc_start_pinjiu`、`rpc_take_back_cock`、`rpc_take_out_cock`、`rpc_tavern_leave_space`、`rpc_tea_house_add_task`、`rpc_tea_house_try_answer`、`rpc_werewolf_game_create_room`、`rpc_werewolf_game_enter_room`、`rpc_werewolf_game_kick_room`、`rpc_werewolf_game_modify_room`、`rpc_werewolf_game_start_battle`、`rpc_werewolf_game_sync_room_by_room_id`

`rpc_whorehouse_action_end`、`rpc_winter_hotpot_add_food`、`rpc_winter_hotpot_cancel_ready`、`rpc_winter_hotpot_fan`、`rpc_winter_hotpot_kick_off`、`rpc_winter_hotpot_leave_table`、`rpc_winter_hotpot_obtain_foods`、`rpc_winter_hotpot_place_seasoning`、`rpc_winter_hotpot_ready`、`rpc_winter_hotpot_take_back_seasoning`、`rpc_winter_hotpot_take_food`、`rpc_world_guild_money_tree_lottery`

`rpc_youxue_answer_quest`、`rpc_youxue_check_can_answer`、`tavern_battle_choose_enter_jianyu`、`tavern_battle_choose_faction`、`tavern_battle_choose_faction_midway`、`tavern_battle_choose_work`、`tavern_battle_help_repair`、`tavern_battle_laugh_repair`、`tavern_battle_pause_repair`、`tavern_battle_repair`、`tavern_battle_spitting`、`tavern_battle_stop_help`

`tavern_battle_stop_laugh`、`tavern_set_jinyan`、`whorehouse_open_ui`

</details>

本次只形成缺口与复核建议，未补锁、未添加处理器、未启动 Wave P12。
