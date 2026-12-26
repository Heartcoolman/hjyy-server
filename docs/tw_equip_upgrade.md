# 台服 63.1.1.79 装备养成

独立安卓实测武器单次及批量强化、发冠强化、无材料提示、普通洗练预览和替换、宝石镶嵌、取下、替换、普通和快速合成。实验角色材料与部分铜钱由本地控制台补充。重启后武器保留强化等级、宝石和洗练预览。强化和镶嵌后的修为、最高修为与属性见看板。

元素攻击影响角色属性与修为。战斗缺少门派元素系数，暂时只结算已核实的伤害项，见[战斗契约](tw_combat.md)。

- `gameplay_opening_rule` 2、4、6 分别为强化 22 级、镶嵌 35 级、洗练 39 级。仅接受本角色装备包或穿戴栏的实例。材料、铜钱、装备数据和人物属性由同一角色事务提交，成功后先发属性再回执。
- `equip_attr_service.py:434–457`、`equip_new/equip_enhance.py:714–746` 调用 `rpc_enhance_equip(ID,No,count)` 或 `rpc_enhance_equip_multi(ID,[[No,count],…],1)`。`imp_equip_attr.py:20–37` 同名加 `_back`，传 action、errcode、bonus_value 三个整数。`equip_attr_consts.py:50–75` 定义成功 112026、失败 112027 及各类错误。
- `EquipEnhance:242,477–550,644–685` 用 `stuff_subtype_map[3].stuff_no_list[2]` 和 `stuff_items` 的 enhance_exp、enhance_cost，扣普通包源石与 base.gold。最后一块可超过装备所需余量，离线按装备上限截断，拒绝多余整块。未核实福缘触发条件，无加成时 bonus_value 为 0。
- `EquipExpLevelManager:38–73` 与 `EquipAttrManager:331–353` 按 enhanced_mode 累加 `equip_enhance_exp.exp_N`。装备上限 enhanced_max，人物限制采用 `equip_enhance_limit[char_level].enhance_max_level`。低于装备上限时拒绝超出人物限制的请求，避免浪费源石。
- `avatar/equips.py:45–46,675–734` 的 power、enhance_level 本人可见且持久，旧装备缺省均为 0。每项加成是本件 BASE_ATTR 对应的 `属性名_rat × enhance_level`，仅穿戴生效。`Equip.score:979` 与 `misc.compute_equip_score:2787` 用原始 BASE_ATTR 算装备分，未见将它加到 EQUIP_CF_SCORE 的依据。修为沿用 formula_player 的稳定属性与历史最高值逻辑。
- 洗练入口见 `equip_attr_service.py:488–541`、`equip_refine.py:529–622`。`rpc_refine_equip(ID,mode,mold,lock_attr_list,plan)` 无锁传 -1、空列表，普通方案传 0。`rpc_confirm_refine(ID,confirm,plan)` 仅 confirm 为真才替换，两个回执均为 `_back(action,errcode)`。
- `EquipRefineFloat:193–237`、`EquipAttrManager:394–512` 和 `common_utility.py:411–439` 按 refine_attr、refine_args 扣萃石和萃玉，按 `mode × 1000 + 装备需求等级` 选择 refine_data，保留指定条目后按权重不放回抽取索引。未开放手气互动与增益，用属性默认手气 0 代入 refine_hudong 的分段公式。
- `avatar/equips.py:58–60,139–140,249–277,797–816` 仅向本人同步并保存预览 refine_info_new 和已采用 refine_info，键从 1 开始，值为属性编号和整数值。只有已采用的穿戴属性进入修为公式。按 refresh_config 的台北时间每日 05:00 和 banshu_refine_limit 判断新角色单件次数，banshu_times_config[1] 总次数开关为 0。
- 镶嵌与取下调用 `rpc_take_on_diamond(ID,slot,No)`、`rpc_take_off_diamond(ID,slot)`。见 `equip_attr_service.py:549–561`、`diamond_select.py:426–431`。同名加 `_back(action,errcode,slot,e_ID,d_No)`。按 `equip_diamond.py:453–481` 和 `imp_equip_attr.py:60–83`，成功时两个状态均用 112026，取下回传原宝石编号。
- `avatar/equips.py:456–461,736–785,852–887` 与 `diamond_select.py:493–524` 规定 1 至 6 孔，按 gem_mode、gem_hole_num、装备强化等级、第六孔人物等级和宝石属性限制。gem_level_skip 可跳过装备 gem_level_max。振击、无咎需 `StuffService:124–131,401–411` 的 IS_DMG_DC，当前角色没有这个解锁标志。
- 取下或替换将旧宝石退回 diamond_stuffs_data，背包放不下时整次撤销。没有发现额外铜钱字段。diamond_info 保存孔号到模板编号，按 gem_prop 和 num_prop 累计穿戴收益。仅支持未精琢的普通装备。
- 宝石合成见 `equip_attr_service.py:459–486`、`jewel_compound_main.py:206–229,416–451,486–554,633–677`、`jewel_compound_fast.py:386–440,449–461,504–526,581–612`。普通 `rpc_sym_diamond(目标号,数量,原料号)` 上限 499，快速 `rpc_quick_sym_diamond(目标号,1,包内数量表,购买数量表)`。同名加 `_back(action,errcode,info)`，成功码为 112026，info 包含 des_No 和 des_count。
- `StuffService:993–1008` 沿 syn_target_gem 校验 unlock_level 与 unlock_rebirth_level。`EquipAttrManager:76–106,172–178` 按 jewel_type_level 反查宝石，合成须同属性，一级单位为 2 的等级减一次方。蓝水晶 2 至 6 级的 syn_material 与客户端正向链不符，依照正向链和类型等级表，拒绝跨属性。
- 普通只升一级。快速允许不同等级，额外购入按商会表初始价和限购结算。仅接入成功率 1 的无保护合成。高阶需龙栖匣的配方不允许经普通请求合成。没有进行转生或高级保护合成验收。
- `growup_misc.py:16–71` 的成长页按穿戴栏强化等级之和除以 grow_data.equip_enhance_power_max 显示百分比，上限 100。宝石、洗练也在客户端计算成长进度。未把进度百分比加进装备分或修为。
- `diamond_select.py:438–476,506–524` 在替换页仍列出包内同号宝石，352–379 为每个编号添加镶嵌按钮，228–229 和 426–431 直接提交。离线若确有同号余量，返回成功并保留已有实例和数量。包内无余量时拒绝。210–217 锁住的振击、无咎分别提示 143109、143110。
- `avatar/equips.py:1271–1284` 另将 stone_add_buff 按穿戴数量计入被动效果。“·至”宝石携带该字段，当前不开放镶嵌，拒绝时不扣宝石。

## R4 一键合成复核（server-only draft）

- 台服 `jewel_compound_fast.py:315–344,386–419,471–526,581–612` 按编号从小到大取背包内同属性低级宝石，最后一档向上取整。商会补缺按编号倒序整除，受限购约束。包内数量可保留 0，采购只传正数，两个映射可有相同编号。唯一快速调用固定传 1，普通合成才传自选数量。
- 手选在已达标时禁止再加，提交只拦不足。离线按请求数量扣料，允许最后一颗使折算量越过目标。映射无顺序，故要求移除一颗已选的最高级材料后必不足。例如一颗 303002 加两颗 303020 折合 5 颗一级，可合一颗需 4 颗一级的 303038。原服对超量的结算方式未实测。
- `StuffService.get_max_level:993` 与快速界面 51、297、364 行限制可选等级。`stuff_items[303092].unlock_level=90`，89 级通常不能选 6 级。越级请求按 `equip_attr_consts` 和 `text_msg` 的目标宝石等级过高返回 112027、112018、空字典。普通面板 651 行另在本地预检提示 112015，不会发该请求。
- `imp_equip_attr.py:85–104` 转发两个 Int 和一个 Dict。快速界面 420 行失败按第二个参数查提示，成功读取 des_No、des_count。协议日志的 diamond_combine_rejected 仅记录数值参数、等级与拒绝码，不保存非数值载荷。未获取四次原始请求的具体参数。

## R5 精炼页缺少可选装备时的提示（server-only draft）

- 台服 63.1.1.79 的 equip_workshop_main.py:178 按 TAB_GAME_ID 取消新功能标记，精炼对应 equip_consts.EQUIP_JINGLIAN_GAME_ID=114。gameplay_opening_service.py:165–178 只在 has_open[114] 尚未置位时发送 rpc_gameplay_open_one(114)。再次点击只触发本地事件，服务端无法逐次识别。
- equip_jinglian_new.py:350–380 只读取穿戴栏 equips_data，按 equips[No].jinglian_mode 筛选。gameplay_opening_rule[114] 的角色门槛是 100 级，当前可精炼的主副武器及四类首饰也从装备 100 级开始。装备包、强化等级和材料数量均不决定列表是否为空。
- imp_notice.py:15 的 rpc_notice_pop(Int, List) 调用 common/gui_service.py:12。common/errcode.py:5803 用参数格式化 HD/bin_table/index110#0 的 text_msg[152216].content（`{0}`），显示个人提示。下发的繁体说明为本地服文案。
- 本地服在首次有效确认 114 后检查。已确认过的旧角色在登录加载完成时补查。仅当角色达到门槛且穿戴栏没有可精炼装备时发送。发送后用服务端私有标记 purify_hint_sent 去重，不改变客户端的已读状态或装备。
