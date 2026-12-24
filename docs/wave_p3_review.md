# Wave P3 合并审查

从 main `c9b8c8c` 依次合入 P3-A `5f87bdb`、P3-B `bbe6c36`、P3-C `4de413e`、P3-D `20f2f4e`，均无冲突。台服归档版本为 63.1.1.79，状态为 server-only draft。

- 副本 Boss 的技能轮转、阶段提示、范围伤害与法阵。技能和命中范围来自 `skill`、`hit_points`，施放时机仍为服务端推断。队友取得锁后需复核战斗轮次、Boss 存活与队友所在场景，成员筛选只接受游戏中的会话。
- `magic_fields` 的 10007、10014、10017、10462（均为 1 级）用 `cs_num` 限制 `cs_no` 的子法阵数，实表依次为 4、5、5、5。无效数量不生成子法阵。
- 场景查询与机关交互。台服 `imp_instance.py:125/133` 的提示和撤回都带机关标识和序号。`spaces.s2040.trap` 和 `spaces.s2041.trap` 均有 5 号交互机关。撤回时需同时匹配场景、副本实例或视野轮次以及序号。
- 装备耐久、修理与分解。暂未接入战斗磨损 `apply_combat_wear()`。
- 称谓穿脱、自定义、道具及属性加成。保留报告、同步权限和模拟客户端对公开称谓字段 `equip_title`、`auto`、`speed` 的适配。

新增两条回归，修复前均失败，修复后均通过。

1. 以 18017 的扇形技能 300402 触发延后命中，分别在队友取锁时模拟 Boss 死亡、重置和队友离本。三个子用例从误扣 1286 点气血变为不扣血，旧命中不再排队。
2. 先在 2040 打开 5 号机关提示，再切换至 2041。未打开新提示时撤回返回失败，打开后只撤回当前提示，原提示保留。

另用内存副本核对 10462 的数量为负数、零或空值时均不生成子法阵，并确认会话已关闭时成员筛选会排除该玩家。

[单元测试](../runtime/HJYY-Dev/checks/wave-p3-review/unit.log) 运行 `PYTHONPATH=src python3 -B -m unittest discover -s tests/unit -p 'test_*.py'`，718 项通过。

[完整套件](../runtime/HJYY-Dev/checks/wave-p3-review/all.log) 运行 `PYTHONPATH=src python3 -B scripts/run_e2e.py --all`，1028 项全部通过，含单元 718、集成 90、端到端及模拟客户端自检 220。看板导入副本仅移除穿插在测试输出中的 11 条 `buff row unavailable` 告警，保留原始日志。

两项验证通过后已删除四个 P3 工作区及对应本地分支。本轮仅在本机使用 Python 验证，尚未用离线台服客户端实测。
