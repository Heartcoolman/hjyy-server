# 台服 63.1.1.79 千斤坠落地（server-only draft）

- 十门派 `skill_panel[(school,10)]` 的 `qianjinzhui` 指向第一段。各自的 `skill[第一段_1].combo` 指向同门派第二段，二者的 `mode=drop`、`start=第一段`，第二段无 `main_skill`。武当为 4101 → 4102，关山为 1010101 → 1010102。
- `skill_base.py:158` 的 `_change_combo` 读取当前段的 combo 和 start。`skill_helper.py:139,656` 上报当前段和命中序号。`skill_state_pre.py:24` 末段上报技能冷却，`skill_base.py:214` 清理时报告结束及主技能冷却。
- 服务端沿用当前场景中尚有效的首段连击窗口、技能栏与主技能冷却，落地按第二段实际编号同步 Skill。已结束并报告冷却、超时、换图或未起手均不允许单发第二段。仍按现有响应返回等待确认或错误。
- `HD/bin_table/skill_dmg` 的 36606 行没有这十组编号的成长行，`hexm/client/data/hit_points.py` 无第二段独立命中键。保留原命中校验，不从其他门派借伤害或给落地补造伤害。待安卓复核。
