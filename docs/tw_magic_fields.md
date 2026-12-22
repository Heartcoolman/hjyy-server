# 云梦技能区域（台服 63.1.1.79，server-only draft）

- `combo_base.py:127` 把动作中的区域编号转成整数。`skill_helper.py:807,872,908` 发送 `combat_magic_field`，使用当前连招、目标和固定等级 1。
- `combat_net_info.py:135` 的 MFCreateNetInfo 共 15 项。按从零起算的 1、2、8、13 读取编号、等级、目标和连招。忽略报文提供的位置、方向、创建者、计时和伤害。
- `magic_fields[324001_1]` 是浮生若梦的替换占位，没有伤害与治疗项。普通治疗只结算 `hit_points[324_1_32401]` 一次。重复占位、错配目标或连招不产生效果。
- `zongpai_skills_dec` 位于 HD/bin_table/index156#68。324201 的 mf_replace 是 324001 到 324002，323201 和 323101 分别将 323004 换成 323005 和 323006。尚无角色的宗派授权，均不接受替换结果。
- 拒绝原因仅按固定类别计数。只有在表内查到的区域才可将规范化整数编号写入协议诊断，不记录上报原文。
- `magic_field.py:785,939` 和 `common/consts/magic_field.py` 定义静态区域、锚点和按方向旋转偏移量。`magic_fields[323001_1]` 以施法者为中心叠加 magic_offset。320001 以目标为中心，首领命中按 reduce_cd_time 减一次冷却。
- `trigger.py:59,76,450,457` 中 js_type=1 立即触发再按 interval 计时，js_type=3 按 interval_list 的绝对偏移触发。服务端在 lifetime 到期前结算，死亡和跨场景后取消。
- `magic_field/component/core.py:35` 复用 `target.py:616,806`。圆柱用表内高度、半径和目标碰撞半径逐个判定。每次按 use_skill_num_per 进入原伤害公式，按 buffs 处理已核实的无条件效果。
- `combat_consts.BUFF_TARGET_ATTACKER_HITTER=12`。323003 和 323007 只在施法者处于范围时，按表给本人 3046 减伤和 540231 标记。仅接入已支持的 RATE_RE_FINAL，额外首领减伤的合并顺序和怒气资源待核实。
- `hit_points[133_1_13303]` 的 damage_pct、damage_weight 都是 0，buffs 指定被击者 1019、5 秒。`combat_info.SkillHitInfo.get_damage_pct:331` 保留零值。此点只处理破甲，不创建伤害、吸血、仇恨或额外击杀。
