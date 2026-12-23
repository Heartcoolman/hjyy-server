# Wave P1 合并与六项修复

范围：依次合入 P1-A `51d051f`、P1-B `ee1f575`，六项修复及回归测试集中提交。
状态：server-only draft；本次只做本机自动化验证，未操作安卓客户端或实体手机。

1. `skill` 表 207/226/217/131/3201/314/421/520/1001011/1001009 等行缺少攻击距离时，改查寻敌距离；两组均缺失时允许锁定目标。另保留有效寻敌距离的越界检查。
2. `skill` 表 705 的 release_count=2、cd=20、common_cd=1.5，1001018 的 release_count=3、cd=8；按审计要求使用 max(cd, 10) 作为剩余次数窗口，count_skill_interval 不再充当过期时间。最后一段只清空次数，由 start_cd/stop 落冷却并防重复报告延期。
3. `hit_points` 表 326_1_32601 的 target=4 为队友增益，禁止作用于怪物；保留 target=2 对怪物的状态效果及队友增益回归。
4. `skill` 表 3201 的 type=6、target_party=(0,) 允许其他 Avatar 目标；百分比属性倍率下限为零，使用真实减防状态 20005_11 与 1048_1 覆盖叠加减防。
5. `stuff_items` 391022 → rewards 106319 → 106310 的奖励为 10321026；505231 → 107072 → 105261 为 10363054。仅当原号不存在且减去 10,000,000 后存在于物品/装备/任务物品表时归一；实测自选箱入包为 321026/363054，另覆盖 301186 的随机奖励。
6. 快捷药栏与 item_settings.updated 保持一致，允许保留同组已有但耗尽的药品配置；新选且未持有的药品仍拒绝。

回归测试新增 10 项，并修正原充能用例的时间与冷却断言；P1 定向测试 60 项通过。
全量命令：`PYTHONPATH=src python3 -B -m unittest discover -s tests/unit -p 'test_*.py'`。
完整套件：`PYTHONPATH=src python3 -B scripts/run_e2e.py --all`（包含单元、集成、端到端，单元不重复计数）。
日志：[单元](../runtime/HJYY-Dev/checks/wave-p1-review/unit.log)、[完整套件](../runtime/HJYY-Dev/checks/wave-p1-review/all.log)。

全量结果：单元 611 项；完整套件 921 项（单元 611、集成 90、端到端及自检 220），全部通过。未使用 pytest。
看板导入使用 all-board.log，仅移除穿插于测试结果行的 buff row unavailable 诊断；完整原始输出保留于 all.log。
