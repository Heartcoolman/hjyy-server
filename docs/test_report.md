# 本机测试报告

## 2026 年 12 月 22 日 M1d.03 和 M1d.04 跨图与失败恢复

完整套件 **160 项全部通过**，含单元测试 61 项、集成测试 41 项、端到端和自检 58 项。单独复跑的 58 项已计入总数。属性演示、Shell 语法检查和 ShellCheck 均通过。

两台安卓的 9 次连接共记录 13 次切图。11 次确认落地，另外 2 次故意忽略落地消息，均自动回到玄沙舵并恢复控制。已复验返程朝向、第二张地图双人同屏、退出重登和超时后再传送。客户端每次切图多一条脚本异常，尚未定位。

[实测和复现方法](m1d_visit.md) · [完整套件](../runtime/HJYY-Dev/checks/m1d-visit/tests-visit-notify.log) · [端到端复跑](../runtime/HJYY-Dev/checks/m1d-visit/e2e-visit-notify.log) · [核对结果](../runtime/HJYY-Dev/checks/m1d-visit/visit-verification.json)

## 2026 年 12 月 22 日 M1d.02 同图定位

完整套件 **150 项全部通过**，其中单元测试 60 项、集成测试 41 项、端到端与模拟客户端自检 49 项。单独复跑的 49 项已计入总数。属性演示、Shell 语法检查和 ShellCheck 均通过。新增[移动限制测试](../tests/unit/test_movement.py)、[定位实验库隔离](../tests/integration/test_lab.py)与[双客户端定位测试](../tests/e2e/test_travel.py)。

两台安卓模拟器共完成 4 次连接、12 次定位和 85 条有效位置上报。摇杆持续越界时拒绝 9 条并向本人纠正 5 次。重启实验服后两名角色都恢复到保存位置。

[完整测试](../runtime/HJYY-Dev/checks/m1d-position/tests-settled.log) · [端到端复跑](../runtime/HJYY-Dev/checks/m1d-position/e2e-settled.log) · [属性演示](../runtime/HJYY-Dev/checks/m1d-position/sync-demo-settled.txt) · [安卓实测与适用范围](m1d_position.md)

## 2026 年 12 月 22 日 M1c 双人同屏

完整套件 **138 项全部通过**，其中单元测试 55 项、集成测试 40 项、端到端与模拟客户端自检 43 项。单独复跑的 43 项已计入总数。资源警告按错误处理。属性演示、Shell 语法检查与 ShellCheck 均通过。

[完整测试](../runtime/HJYY-Dev/checks/m1c-pair/tests-privacy.log) · [端到端复跑](../runtime/HJYY-Dev/checks/m1c-pair/e2e-privacy.log) · [属性演示](../runtime/HJYY-Dev/checks/m1c-pair/sync-demo-privacy.txt) · [双安卓逐项实测](m1c_pair.md) · [会话与截图核对](../runtime/HJYY-Dev/checks/m1c-pair/pair-verification.json)

这轮增加了双人实验环境隔离、停步和反向跑动、重连、跨接收者属性筛选与错误回滚等测试。单独在两台安卓模拟器核对了 3 份会话，81 条位置上报通过，无服务端错误或移动拒绝。客户端仍有脚本异常和未实现的方法。背包与余额权限使用本机 Python 客户端和临时库验证，安卓只验证武器显隐和本人血量等可观察变化。

## 2026 年 12 月 22 日 M1 场景实验服

完整套件 **125 项全部通过**。其中 54 项单元测试、35 项集成测试和 36 项端到端及模拟客户端自检。单独复跑的 36 项已计入总数。运行时把资源泄漏警告视为错误。属性演示、Shell 语法检查与 ShellCheck 也通过了。

[完整日志](../runtime/HJYY-Dev/checks/m1-framework/tests.log) · [端到端复跑](../runtime/HJYY-Dev/checks/m1-framework/e2e.log) · [属性演示](../runtime/HJYY-Dev/checks/m1-framework/sync-demo.txt) · [操作步骤与截图](m1_framework.md)

| 本次增加的测试 | 数量 |
|---|---:|
| [表、离线导入、方法名称对照](../tests/unit/test_tables.py) | 7 |
| [旧库与实验库隔离](../tests/integration/test_lab.py) | 2 |
| [按会话检查视野事件和统计](../tests/integration/test_emulator_report.py) | 1 |
| [视野、同步、断线、回滚、重试、热重载](../tests/e2e/test_framework.py) | 9 |

**安卓实际画面单独验收，不计入上述用例。** 两次正式复测均使用恢复后的开发脚本，在玄沙舵显示一位模板为 15147 的 NPC。第一次用摇杆走出再返回，随后在相同视角手动移除和重建。第二次重启实验服后保留等级 2 和生命值 42，最后恢复等级 1 和生命值 100。两次均无服务端错误、无重复创建、无移动拒绝。各有 12 次既有客户端脚本异常上报。两次去重后有 44 种未处理调用，其中 3 种还无法确认名称。

[首次会话](../runtime/HJYY-Dev/checks/m1-framework/report-clean1.json) · [重启后会话](../runtime/HJYY-Dev/checks/m1-framework/report-clean2.json) · [资源逐文件对照](../runtime/HJYY-Dev/checks/m1-framework/resources-final.json) · [原有文件校验](../runtime/HJYY-Dev/checks/m1-framework/protected-final.log) · [备份校验](../runtime/HJYY-Dev/checks/m1-framework/backup-final.log)

## 2026 年 12 月 22 日 M0 基线

完整套件 106 项全部通过。单独复跑的 27 项端到端用例包含在 106 项内。以下命令在服务端根目录运行，使用独立临时数据库。

~~~sh
python3 -B -W error::ResourceWarning scripts/run_e2e.py --all
python3 -B -W error::ResourceWarning scripts/run_e2e.py
python3 -B scripts/demo_sync.py
~~~

| 测试组 | 通过数 | 本轮重点 |
|---|---:|---|
| 单元测试 | 47 | 创建属性类型、两种实体的地图上报、属性投递与回放 |
| 集成测试 | 32 | 重名回滚、草稿隔离、存档、移动、日志轮转和会话统计 |
| 端到端及模拟客户端自检 | 27 | 开发包身份格式、创角、外观、角色切换和进场 |

[完整运行日志](../runtime/HJYY-Dev/checks/entry-probe/latest-tests.log) · [单独复跑](../runtime/HJYY-Dev/checks/entry-probe/latest-e2e.log) · [属性演示](../runtime/HJYY-Dev/checks/entry-probe/sync-demo.txt)

安卓游戏本体的手动测试另见[模拟器实测](emulator_offline.md)。模拟器的开发包可完成两种门派创角和重登，进场期间有未实现的业务调用及脚本异常。服务端测试通过不代表这些玩法已经完成。

## 历史基线

首次加入选角和属性同步时共 84 项通过。原始样本和旧存档核对见[离线复验记录](tw_offline_verification.md)。下方 52 项为更早的 Phase 1 基线。

## Phase 1 测试报告

2026 年 12 月 21 日，本机 Python 3.14.3、protoc 34.1、protobuf 7.34.1、cryptography 48.0.0。完整验证 52 项全部通过，用时 4.044 秒。单独复跑端到端套件 14 项全部通过，用时 2.765 秒。后者包含在前者中。

~~~sh
cd ./hjyy-server
python3 -B -W error::ResourceWarning scripts/run_e2e.py --all
python3 -B scripts/run_e2e.py
~~~

| 测试组 | 通过数 | 主要检查 |
|---|---:|---|
| 传输单元测试 | 10 | 半包、粘包、跨阶段、解压边界、持续流、顺序及队列关闭 |
| 协议单元测试 | 14 | 固定字节、必填字段、29 项索引、递归容器、两套 ID、状态检查 |
| 存储与配置集成 | 7 | 迁移、并发重名、账号归属、跨服隔离、事务回滚、二进制外观 |
| 生命周期集成 | 7 | 关服保存、周期保存、清理定时器、已销毁实体、位置归属、日志脱敏和身份校验 |
| 真实回环 TCP 场景 | 12 | 首登、重登、重启、异常、重复在线、定时和并发 |
| 独立模拟器自检 | 2 | 固定字节和两段超时分支 |

## 实际结果

- 重新生成四份 Python 模块后逐字节一致。四份原始协议副本与研究工程文件逐字节一致，清单中的摘要一致。
- 主角创建到零参激活、激活到传送消息的两段间隔均低于 1 秒。模拟器分别用 5 秒期限，缺失消息的测试通过缩短期限触发两个分支。
- 10 条并发连接各发送 1,000 次移动，服务端计数 10,000，各角色最终坐标匹配。另跑 100 次重新握手、选角进图和退出。模拟时间推进 600 秒，收到 10 次角色心跳与 3 次对时请求。
- 在角色仍在线、另一条连接尚未握手时关闭服务器，已写回最后坐标。两个连接均关闭，在线数及会话数归零，没有遗留命名的会话、写入或保存任务。
- 未知方法日志只记录参数类型与数量，已检查测试敏感值未出现在日志。无效身份、重名、错误角色和非法位置均按预期处理。
- 另用两个终端进程在 127.0.0.1 的 19001 端口实跑两次客户端。首次创建“少侠001”，再次选择同一角色，正常退出。手动运行日志中共记录两次账号心跳、两次角色心跳、四次对时和两次移动，错误日志为空。服务端已停止。

测试采用自建模拟身份和密钥，未连接第三方服务器，也未运行手机上的客户端。真实地图加载、对时事件编号等限制见 [兼容性清单](compatibility.md)。
