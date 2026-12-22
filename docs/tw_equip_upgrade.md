# 台服 63.1.1.79 装备养成（server-only draft）

- `gameplay_opening_rule` 2、4、6 分别为强化 22 级、镶嵌 35 级、洗练 39 级。仅接受本角色装备包或穿戴栏的实例。材料、铜钱、装备数据和人物属性由同一角色事务提交，成功后先发属性再回执。
- `equip_attr_service.py:434–457`、`equip_new/equip_enhance.py:714–746` 调用 `rpc_enhance_equip(ID,No,count)` 或 `rpc_enhance_equip_multi(ID,[[No,count],…],1)`。`imp_equip_attr.py:20–37` 同名加 `_back`，传 action、errcode、bonus_value 三个整数。`equip_attr_consts.py:50–75` 定义成功 112026、失败 112027 及各类错误。
- `EquipEnhance:242,477–550,644–685` 用 `stuff_subtype_map[3].stuff_no_list[2]` 和 `stuff_items` 的 enhance_exp、enhance_cost，扣普通包源石与 base.gold。最后一块可超过装备所需余量，离线按装备上限截断，拒绝多余整块。未核实福缘触发条件，无加成时 bonus_value 为 0。
- `EquipExpLevelManager:38–73` 与 `EquipAttrManager:331–353` 按 enhanced_mode 累加 `equip_enhance_exp.exp_N`。装备上限 enhanced_max，人物限制采用 `equip_enhance_limit[char_level].enhance_max_level`。低于装备上限时拒绝超出人物限制的请求，避免浪费源石。
- `avatar/equips.py:45–46,675–734` 的 power、enhance_level 本人可见且持久，旧装备缺省均为 0。每项加成是本件 BASE_ATTR 对应的 `属性名_rat × enhance_level`，仅穿戴生效。`Equip.score:979` 与 `misc.compute_equip_score:2787` 用原始 BASE_ATTR 算装备分，未见将它加到 EQUIP_CF_SCORE 的依据。修为沿用 formula_player 的稳定属性与历史最高值逻辑。
- 洗练入口见 `equip_attr_service.py:488–541`、`equip_refine.py:529–622`。`rpc_refine_equip(ID,mode,mold,lock_attr_list,plan)` 无锁传 -1、空列表，普通方案传 0。`rpc_confirm_refine(ID,confirm,plan)` 仅 confirm 为真才替换，两个回执均为 `_back(action,errcode)`。
- `EquipRefineFloat:193–237`、`EquipAttrManager:394–512` 和 `common_utility.py:411–439` 按 refine_attr、refine_args 扣萃石和萃玉，按 `mode × 1000 + 装备需求等级` 选择 refine_data，保留指定条目后按权重不放回抽取索引。未开放手气互动与增益，用属性默认手气 0 代入 refine_hudong 的分段公式。
- `avatar/equips.py:58–60,139–140,249–277,797–816` 仅向本人同步并保存预览 refine_info_new 和已采用 refine_info，键从 1 开始，值为属性编号和整数值。只有已采用的穿戴属性进入修为公式。按 refresh_config 的台北时间每日 05:00 和 banshu_refine_limit 判断新角色单件次数，banshu_times_config[1] 总次数开关为 0。
