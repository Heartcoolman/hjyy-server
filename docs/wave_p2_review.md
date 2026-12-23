# Wave P2 合并审查

从 main `f55831a` 依次合入 P2-A `1bbbd6f`、P2-B `da1a703`。仅做本机 Python 验证，状态为 server-only draft。

依据为台服 63.1.1.79 离线归档。

1. `skill[705_1].target_party=(0,1,4)`，而 `magic_fields[705001_1]` 仅作用于怪物。中心按施法技能的阵营、射程和存活要求选择，作用范围仍查阵法表。
2. `magic_fields[413001_1]` 的 4016 指向施法者，无怪也要生效。命中时只补发尚未处理的友方及其他目标效果，保留原条件检查和单目标上限。
3. 友方增益与治疗取得锁后再次检查死亡和场景，避免选中后状态变化。
4. `hit_points[310_1_31001].buffs` 中 11 号效果持续 5 秒。缺失或无效时沿用 3 秒。
5. `buffs` 表 1018、540022 的护盾为气血上限的 20%，7865 的气盾为 100。同编号效果起始时间改变时重建护盾。气盾耗尽删键且本次效果不再补盾，死亡时清除失效护盾。

新增 8 项回归，另更新阵法注册、战复时长和气盾耗尽的断言。首轮混合阵营测试有 3 个子用例失败，改用非致死伤害隔离死亡清除效果的影响，保留增益次数断言。
[单元测试](../runtime/HJYY-Dev/checks/wave-p2-review/unit.log) 使用 `PYTHONPATH=src python3 -B -m unittest discover -s tests/unit -p 'test_*.py'`，646 项通过。
[完整套件](../runtime/HJYY-Dev/checks/wave-p2-review/all.log) 使用 `PYTHONPATH=src python3 -B scripts/run_e2e.py --all`，包含单元测试。
完整套件 956 项全部通过，含单元 646、集成 90、端到端及模拟客户端自检 220。看板导入副本仅移除穿插在结果行中的 `buff row unavailable` 诊断，原始日志保留。
两处临时工作区和对应本地分支已在验证通过后删除。
