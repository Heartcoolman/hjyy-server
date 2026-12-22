# 台服 63.1.1.79 角色成长契约

- `hexm/client/data/attr_formula_data/formula_{player,monster}.py` 的 Targets、Leaves、Exprs 分别为 767/1126/3311 和 425/202/1104 项。只读取声明数据，不执行代码。每个叶节点的归档初始值都是 0。配置行来自当前实表，不能用公式导出时的占位计算结果代替。
- `python3 -B scripts/prepare_tw_formulas.py` 从现有只读归档按固定模块导出两张计算图，放在独立运行目录。已有文件只校验，不覆盖。加 `--check` 仅复核。服务启动只读已锁定摘要的数据文件。
- `BinopListExpr` 的操作数是有序节点引用，子表达式另有编号。按原次序求值并在一次调用中共享已算节点。原图 `random(0,9,...)` 的示例为 8.49897417045，使用区间内浮点抽样。`rand_or_fix` 未见函数体，仅在范围修正为零时按两端插值，此行为是离线推断。
- 玩家节点 3133 对 3132 向下取整，合计 ALIVE_ABILITY、OUTPUT_ABILITY、SKILL_ADD_XIUWEI、2600、EQUIP_CF_SCORE、AP_XIUWEI、ZF_XIUWEI。生存和输出取稳定属性，不把临时效果计入。节点 3130 和 3061 的权重均为 0.01。
- `skill_panel[(school, slot)]` 给出技能、解锁级别、槽位及 xiuwei_weight。普通技能、轻功和绝学分开计权。`common/misc.py:get_skill_enhance_cost` 第 202–234 行用下一等级查 `skill_enhance_level_str_key`，当前等级查 `skill_enhance_money_str_key`。轻功看 `skill_intensify`，绝学看 `juexue_enhance` 和 `juexue_enhance_exp`。
- `common/consts/second_school_consts.py:get_school_level_key:55` 和 `character_property_use_exp.py:155` 表明最后一段是第二门派的攻击类型，普通门派为 0，关山按旧门派取值，缺省 1。转生等级单独索引 `avatar_rebirth_attrs`，未转生查 0 级。
- `common_prop/attr_base.py:14–19`、`other_avatar/attr.py:19` 声明血量和气力上限公开。战斗细项、修为、内力、技能和背包只给本人。历史实验角色继续只显示 1/1。首登或旧版满血迁移为当前上限，后续重算只截断溢出，零血量不自动恢复。`player_base.py:177` 的 max_xiuwei 按历史最高保留。
- 图中 HP_MAX 最后加上 max(1, 锁血项)，修为 V_HP 仍取 STEADY_HP_MAX。生活玩法尚未开启，关闭 F_NAILI_QG_Value 这条生活耐力加成，基础气力取 `jump_resume[school].QP_total`。不推测未开放的装备、帮派和临时增益。
- `avatar/skill_item.py:126,243` 和 `skill_upgrade_handler.py:33–61,110,145` 用 skill_enhance(ID) 或 skill_quick_enhance(列表) 发起。经 `imp_skill_panel.py:14`、`skill_service.py:135` 回传 rpc_skill_manager，事件分别为 enhance、quick_enhance_all。成功单项回包携带 ID，费用和等级在同一存档事务更新。一键升级按第 247 行顶级费用循环算到当前人物等级，整批不足不扣。
- `main_player.py:289–292` 本地播放 44，向旁观者同步 Levelup(39) 和 No=44。`sync_levelup.py:15` 消费 No。角色经验使用 `player_exp_level` 累计门槛，不公开累计经验。
- 实表服的 `@exp 正整数` 和战斗、任务奖励共用 `tw.grant_exp`。在同一角色事务中重算属性并写入存档，提交后才发升级事件。重复业务键不重发。台服 `avatar_attrs['1_200_0']` 原始行缺 HP_MAX 等 14 项，拒绝该行并回滚。
- 台服声明中 XIUWEI、max_xiuwei 标记持久化，未声明本人同步。本服额外投影给本人。MP、GP 默认只发本人。后续装备养成在 `equipment.bonuses(state, tw)` 提供英文名及 CF_SCORE，成长层加 EQUIP_ 前缀。

## 人物面板

- 首轮安卓角色和装备页均停在“拉取中”。`bag_new/player_equips.py:507,518,618,685–688` 读取属性缓存并监听 E_GET_ATTRS_BACK。`AttrService:32–34,87–96` 登录预取及页面查询发送 `rpc_get_attr(字段列表)`，仅 `rpc_get_attr_back(字典)` 更新该缓存。
- `character_property_info.py:1080–1124,1548–1560` 区分 STEADY、VARI 与门派属性。合计取已提交的本人属性，分项共用同一组输入重算。图外的已声明项目取原属性默认值，缺乏来源的 BUFF_SP、BUFF_SCHOOL 与 IS_DMG_DC 不填数值。`ZongMenLoading:32,99` 的 base 请求不展开私人信息。
- 台服 HP_MAX 公式在两个分项之外还加了 `max(1, …)`。20 级云梦分项之和 2114，上限 2115。依照 `get_attr_from_data:1108–1113` 优先显示总值的逻辑，本服在同时请求两个气血分项时附上 HP_MAX。
- `CharacterService:140,159–201` 与 `character_const.py:25,30` 用 `character_get_core_data(字段列表)` 查询 `character_core_attr.prop_name_value`，回 `rpc_character_event({event:17, error_code:0, data:结果})`。20 条表记录对应 12 个不同公式目标。
- 已查询字段仅在当前连接中跟踪。本人属性增量后追加变化的查询结果。修为增加才按 `imp_attr.py:27` 和 `xiuwei_increase_tip.py:45–71` 发送 `rpc_xiuwei_increase({old_xiuwei, new_xiuwei})`。主动刷新时机是本地推断，待安卓复验，当前为 server-only draft。

## 台服背包

- `StuffService.clear_up_stuff:1471` 和 `BagMain:970,1105` 使用 rpc_clear_up_stuff(种类)，回 rpc_stuff_operation_back(6, 错误码, 成功时含 stuff_type)。普通包按原格位顺序合并并前移，任务与装备只去空格。失败也回操作 6 解除界面锁。
- `BagMain:203–257,302–303,374–385` 打开背包时遍历分页自动整理。`stuff_consts.py:7–55,636–676,785–860` 对应 28 个额外类别，含家园 -1。仅未创建或空的分页返回成功，未知类别及尚未支持的非空容器仍拒绝。
- `StuffService.force_wrap_stuff:1468` 使用 rpc_force_wrap_stuffs([it.ID for it in items])，`stuff_consts.py:270` 对应操作 14。直接调用目录漏掉了列表推导。`python3 -B scripts/inspect_tw_archive.py --stack` 复核该行、函数、ID 列表构造与单参数调用。仅接受本人同模板、相同元数据的完整实例集合。
- 客户端 `rpc_swap_stuff` 在 `bag_new/stuff_func.py:2178–2188` 交换外观模板。未找到普通格位拆分或移动的请求。终端使用 `@split 源格 数量 空格位`、`@move 源格 目标格` 和 `@merge 源格 目标格`，格号从 1 起。拆分保留原实例并创建新实例，移动可交换，合并要求目标能完整容纳。
- `StuffService:1125,1261` 发送 rpc_use_stuff(ID)、rpc_use_stuff_multi(ID, count)。`imp_stuffs:14`、`StuffService:251–271` 消费 rpc_stuff_operation_back(1, 错误码, 含 No 的字典)。一次只允许一份，经本人背包校验成功后扣减。物品使用、恢复与错误码取 `stuff_consts.py:136–139,286–317,866`。
- 确认 31 个 type=3、use_func=13、subtype=13–16、f_use_location=1 的模板。食品还须出现在 `stuff_mp_hp_food` 中。`drug_consts.py:9` 明确每秒生效。药品按 medicine_cd 冷却，食品无独立冷却列，本服暂以 recover_time 阻止同类效果叠加。315012 的描述明确立即 40%、每秒 3%，每次按当前血量上限向下取整。
- `avatar/__init__.py:648` 和 `avatar/drug.py:21,23,28,30` 的 drug_data 及四项冷却都只给本人。`StuffService:1567–1592` 需要开始时发秒数、结束时发 0，重登重建剩余秒数。服务端单独记录品号、开始毫秒和已结算秒数，离线时间按实际经过秒数补算，死亡取消后续回复，保留冷却。
- `NpcshopService.buy:262` 仅有商品号和数量，`StuffService.sell_stuff:1396` 仅有实例和数量。服务端保留限购、库存和事务校验。没有请求流水号时，无法凭参数区分同一商品的再次购买和旧请求重发。
