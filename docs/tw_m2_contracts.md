# 台服 63.1.1.79 扩展契约

证据均在相邻只读研究目录。保留 73 张核心表与五组既有补充表。新增的 [23 张表](../../hjyy-server-research/exported_tw_data/m2de_supplement/exported_tables_manifest.json) 共 46,799 行。仅 `move_speed` 与既有组重复，两份文件必须完全相同。该基线合计 113 张，后续新增见[补充表](tw_supplements.md)。静态推断仍须在离线安卓上验证。

- [战斗与复活](../../hjyy-server-research/M2D_COMBAT_DEATH_SPEC.md)依据 `hit_server.py:43,652`、`sync_combat_effect.py:80`。事件从 0 开始。命中 9 使用真实连招和命中点，非技能效果 1。死亡 10 前先发血量，玩家发三元组，怪物发击杀数据。复活 11 前先恢复血量，再发位置和朝向。
- [属性、装备与脚本](../../hjyy-server-research/A2_SCRIPT_ERRORS_AND_ATTR_SPEC.md)依据 `formula_player.py`、`avatar_attrs`、`school_attrs` 和 `equip_attr_name`。按门派、等级和转生次数取基础行。修为另核公式节点。经脉按 `jingmai_graph` 建 10 个空方案，人物资料只用空容器，不能泄露本人经脉。
- [轻功、坐骑与私聊](../../hjyy-server-research/M2E_QINGGONG_MOUNT_SPEC.md)依据 `jump.py:236,610`、`sync_jump.py:25`、`sync_ride.py:23`、`chat_manager.py:758`。轻功事件 18、19、21 只发旁观者，坐骑事件 41、43、44 同时发本人。普通私聊不套用公屏冷却。
- [同步事件](../../hjyy-server-research/exported_tw_data/tw_sync_events.json)共 190 个。[属性声明](../../hjyy-server-research/exported_tw_data/tw_property_schema_full.json)覆盖 671 个模块、1,292 个类和 7,297 项声明，8 项标记未解析，不据此开放权限。
- `TwData.load()` 按原有方式读取本机导出。裸 `ExportRows()` 仍只读核心清单。`python3 -B scripts/verify_tw_tables.py --extra --m2` 校验全部分组、事件与属性，数据及归档不进入 Git。
