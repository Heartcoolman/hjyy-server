# 手机金陵落地与交互清理，台服安卓 63.1.1.79

无目标千斤坠已在离线安卓验证，其余清理动作保留 server-only draft。手机原始现象见 runtime/HJYY-Dev/checks/phone-play/repair/before-*.jsonl。

- 同一证据目录上级的 phone-4102-cues.json 核对了 MHexData 的七片 skill_cues 共 62344 行。school_show[4].model_id_2 的 1003 和 1009 均在落地 4102 发出 104（CUE_SKILL_HIT），data 是 210101。skill[4102_1].hitpoint 列的是另一个号 110101。
- combo_base.py:136–139 传动画值，skill_item.py:116–121、hit_consts.py:6–13 按当前段和固定等级 1 拼键。skill_helper.py:565–573 本地找不到数据时回退 101_1_10101，:654、:677–687 仍传原键。由此预计为 4102_1_210101，日志没有保存原键。empty_selection 只描述第六项，第五项才是受击列表。
- hit_points_str（index72#26）、hit_points_int（index129#100）、skill_dmg（index61#0）均无对应行。只消费有效连击的空命中一次。有受击目标时记录缺表，不套用 2101 或 101 的判定和伤害。
- 以下四个请求在 rpc_catalog_full.json 和手机日志均为零参数。AnqiService.take_off_life_weapon:131–133、close_umbrella:249–250 分别发 rpc_life_equip_unequip、rpc_life_equip_close_umbrella。other_avatar/anqi.py:14–15 与 interact_com.py:800 说明 anqi_data.life_equip_no、life_equip_open_umbrella 清零。life_equip_data[348034] 是油纸伞。imp_equip_attr.py:225 的 rm_from_body 用于损坏，不在这里发。
- InteractComService.is_sit_down:856、stand_up:941–944 查看 interactcom.chair_info 并请求站起。other_avatar/interactcom.py:33、component/interactcom/interactcom.py:201、292–302 对应实体键和文本值。先清当前座位，再按 imp_interactcom.py:91、stand_up_back:1004–1006 回 rpc_interactcom_stand_up_back(ERR_OK)。
- DamageStatService._init_history_data:206、clear_self_stat:520–526 发 damage_stat_clear_self。avatar/damage_stat.py:83–86、282、420、498–500 给出个人周期与两份明细的重置方式。imp_damage_stat.py:15–19、damage_stat_consts.py:83、damage_stat_service.py:696–701 以 damage_stat_do_event 字典转发 EVENT_SYNC_PLAYER_CLEAN_STAT，客户端重新读取明细。只处理个人数据，保留队伍和本地历史。
