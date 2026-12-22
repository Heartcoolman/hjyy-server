# 台服 63.1.1.79 角色成长契约

- `hexm/client/data/attr_formula_data/formula_{player,monster}.py` 的 Targets、Leaves、Exprs 分别为 767/1126/3311 和 425/202/1104 项。只读取声明数据，不执行代码。每个叶节点的归档初始值都是 0。配置行来自当前实表，不能用公式导出时的占位计算结果代替。
- `python3 -B scripts/prepare_tw_formulas.py` 从现有只读归档按固定模块导出两张计算图，放在独立运行目录。已有文件只校验，不覆盖。加 `--check` 仅复核。服务启动只读已锁定摘要的数据文件。
- `BinopListExpr` 的操作数是有序节点引用，子表达式另有编号。按原次序求值并在一次调用中共享已算节点。原图 `random(0,9,...)` 的示例为 8.49897417045，使用区间内浮点抽样。`rand_or_fix` 未见函数体，仅在范围修正为零时按两端插值，此行为是离线推断。
- 玩家节点 3133 对 3132 向下取整，合计 ALIVE_ABILITY、OUTPUT_ABILITY、SKILL_ADD_XIUWEI、2600、EQUIP_CF_SCORE、AP_XIUWEI、ZF_XIUWEI。生存和输出取稳定属性，不把临时效果计入。节点 3130 和 3061 的权重均为 0.01。
- `skill_panel[(school, slot)]` 给出技能、解锁级别、槽位及 xiuwei_weight。普通技能、轻功和绝学分开计权。`common/misc.py:get_skill_enhance_cost` 第 202–234 行用下一等级查 `skill_enhance_level_str_key`，当前等级查 `skill_enhance_money_str_key`。轻功看 `skill_intensify`，绝学看 `juexue_enhance` 和 `juexue_enhance_exp`。
