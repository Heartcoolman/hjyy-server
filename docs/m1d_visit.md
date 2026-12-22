# M1d.03 和 M1d.04 跨图往返与失败恢复

本页保留早期离线实验的复现记录。旧场景和衣柜只在独立回归测试中使用。当前实验服以[台服归档字段和验证边界](tw_contracts.md)为准。

2026 年 12 月 22 日，两台离线安卓模拟器在玄沙舵（74）和第二张地图（2104）之间完成了分开、重逢、移动、返程和中途退出重登。此功能通过 Mac 本地终端触发。还没有接入地图界面、传送点交互、费用或副本玩法。

[在第二张地图同屏，华山视角](../runtime/HJYY-Dev/checks/m1d-visit/shots/18-both-move-a.png) · [云梦视角](../runtime/HJYY-Dev/checks/m1d-visit/shots/18-both-move-b.png) · [回到玄沙舵](../runtime/HJYY-Dev/checks/m1d-visit/shots/15-return-a.png) · [九次连接的核对结果](../runtime/HJYY-Dev/checks/m1d-visit/visit-verification.json)

## 复测步骤

1. 沿用[双人离线环境](m1c_pair.md)及[定位模式](m1d_position.md)。在项目根目录运行 `python3 -B scripts/serve_lab.py --travel`。两份安卓副本只映射到本机的 19001 端口，使用独立的定位实验库。
2. 两人进场后，在本地服务端终端输入 `@status`。本次华山编号为 3，云梦为 5。重登后编号会变。以下命令中的数字要改为本次实际编号。
3. 输入 `@as 3 @map 2104`。`pending` 为真时只表示已请求切换。等它变为假，再用摇杆移动。云梦此时只看得见原地的 NPC。输入 `@as 3 @map home` 返回出发点。`@map 74` 效果相同。
4. 两人同去时，先让一人走开几步，避免两人站在同一点。在 2104 只有另一名玩家可见。退出一人后，另一人视野中应立即移除他。重登回到 74 的原位置和朝向。测试结束用 `@quit` 关闭服务并按双人文档撤销映射。
5. 复测超时时，单独启动 `python3 -B -m tests.visit_timeout_lab`。它与正常定位实验服使用同一个本地端口，不能同时运行。[测试入口](../tests/visit_timeout_lab.py)只忽略第一次去第二张地图时的移动上报。返程和后续传送照常处理。不会删除资源或操作手机。

## 发生了什么

**同图和分图。** [出发前](../runtime/HJYY-Dev/checks/m1d-visit/shots/11-home-a.png)华山能看见云梦和 NPC。华山到达[第二张地图](../runtime/HJYY-Dev/checks/m1d-visit/shots/14-walk-a.png)后，[云梦只看见 NPC](../runtime/HJYY-Dev/checks/m1d-visit/shots/14-walk-b.png)。[返程时](../runtime/HJYY-Dev/checks/m1d-visit/shots/15-return-b.png)云梦重新看见华山。下一趟两人都去了 2104。华山接收了云梦的位置和停步。华山在 2104 退出后，[云梦单独留在原处](../runtime/HJYY-Dev/checks/m1d-visit/shots/19-after-drop-b.png)。华山[重登回到玄沙舵](../runtime/HJYY-Dev/checks/m1d-visit/shots/21-returned-a.png)，原来编号 3 的角色退出后才创建编号 7 的新实例。

**返程朝向。** 首轮华山回到正确位置，却沿用了第二张地图的朝向，约为 -2.608 弧度。原朝向约为 0.677 弧度。加上方向检查后，第二轮重现了这个输入。服务端拒绝后向本人补发预定位置与朝向，约 0.17 秒后收到正确值。云梦返程时客户端最初给了其他位置，也被纠正到出发点。

**超时恢复。** 两轮都保留 25 秒计时器，只有测试服务端刻意省略对位置消息的处理。首轮角色曾在[空中](../runtime/HJYY-Dev/checks/m1d-visit/shots/24-timeout-guest-a.png)和[水里](../runtime/HJYY-Dev/checks/m1d-visit/shots/25-still-unconfirmed-a.png)等待。增加加载通知处理后，约 6.29 秒收到 `loading_completed`，本地服务端补发预定落点。[等候中的华山站在室内](../runtime/HJYY-Dev/checks/m1d-visit/shots/32-retry-wait-a.png)，[云梦看不到他](../runtime/HJYY-Dev/checks/m1d-visit/shots/32-retry-wait-b.png)。自动返回后，[华山可以走动](../runtime/HJYY-Dev/checks/m1d-visit/shots/34-walk-b.png)。随后从新位置[再次前往 2104](../runtime/HJYY-Dev/checks/m1d-visit/shots/35-normal-a.png)并[回到新位置](../runtime/HJYY-Dev/checks/m1d-visit/shots/36-cross-again-a.png)。

| 模拟故障 | 忽略位置消息 | 加载后补发 | 发起返程 | 返程耗时 | 恢复后移动距离 |
|---|---:|---:|---:|---:|---:|
| [首次](../runtime/HJYY-Dev/checks/m1d-visit/report-a-timeout.json) | 41 | 0 | 25.018 秒 | 4.002 秒 | 4.040 |
| [修正后](../runtime/HJYY-Dev/checks/m1d-visit/report-a-retry.json) | 7 | 1 | 25.089 秒 | 4.202 秒 | 3.251 |

时间从服务端日志计算。移动距离指起点和停止点之间的三维距离。两次都没有在等待期间把角色加入新场景的可见列表。缺资源、主动报告加载失败、返程也未确认和发送中断由 [Python 端到端测试](../tests/e2e/test_visits.py)覆盖。未在安卓侧人为破坏地图文件。

## 数据和保护措施

- [场景表](../tests/fixtures/world.json)只登记 74 与 2104 的往返。2104 使用本地研究资料中的一处可站立样本，不代表正式入口或整张地图。两张测试区的水平范围相互分离。当前的位置消息没有经过验证的地图序号，同一地图同一点的延迟消息仍有可能无法区分。
- [切图服务](../src/hjyy/services/visits.py)先清理当前角色的视野，给新场景分配独立的视野版本。保留本人的属性订阅。临时地图只使用角色位置副本。定时保存和退出使用常驻地图的最后位置。
- [落地判定](../src/hjyy/entities/player_avatar.py)需要明确的水平坐标和朝向。位置与目标相差不超过 0.5 个单位，朝向偏差不超过 0.05 弧度。加载完成只能提示补发。通知里的坐标不会修改预定落点。超时时只自动返程一次。返程也未确认时保留原存档并等待有效位置，不反复切图。
- [控制台](../runtime/HJYY-Dev/checks/m1d-visit/commands.jsonl)拒绝了地图 999 和等待落地期间的同图定位。定位实验库的 `sync_state` 表与测试前逐行相同。[重登后的存档](../runtime/HJYY-Dev/checks/m1d-visit/db-a-round.json)和[最后的存档](../runtime/HJYY-Dev/checks/m1d-visit/db-a-retry.json)均通过 SQLite 完整性检查。
- 九次连接共接受 101 条位置上报，收到 13 次切图中的 11 次落地确认，另 2 次是故意不确认的去程。没有服务端异常、重复创建、可见顺序异常或额外旁观字段。四轮合计发现 44 种未实现调用，其中 4 种名称待确认。该数字包含修正前的样本，不能直接和双人移动样本比较。
- [最后一轮华山进场](../runtime/HJYY-Dev/checks/m1d-visit/a-retry-ready-health.log)有 12 次脚本异常上报，[经历四次切图后](../runtime/HJYY-Dev/checks/m1d-visit/a-retry-after-health.log)为 16 次，[留守云梦](../runtime/HJYY-Dev/checks/m1d-visit/b-retry-after-health.log)仍为 12 次。没有致命信号。现有日志没有对应调用栈，原因待查。未修改客户端、研究文件或已有存档。

[首轮华山](../runtime/HJYY-Dev/checks/m1d-visit/report-a-first.json) · [首轮云梦](../runtime/HJYY-Dev/checks/m1d-visit/report-b-first.json) · [修正后华山](../runtime/HJYY-Dev/checks/m1d-visit/report-a-round.json) · [云梦](../runtime/HJYY-Dev/checks/m1d-visit/report-b-round.json) · [华山重登](../runtime/HJYY-Dev/checks/m1d-visit/report-a-rejoin.json) · [超时首轮留守端](../runtime/HJYY-Dev/checks/m1d-visit/report-b-timeout.json) · [超时复测留守端](../runtime/HJYY-Dev/checks/m1d-visit/report-b-retry.json)

本轮结束时，两份模拟器的映射均已撤销，实验服和两个安卓副本已退出。13 项原文件、6 项原模拟器磁盘和备份清单内 11 项的 SHA-256 校验全部通过。

[回环连接](../runtime/HJYY-Dev/checks/m1d-visit/both-local.log) · [华山副本清理](../runtime/HJYY-Dev/checks/m1d-visit/unbridge-a.log) · [云梦副本清理](../runtime/HJYY-Dev/checks/m1d-visit/unbridge-b.log) · [原文件](../runtime/HJYY-Dev/checks/m1d-visit/protected-final.log) · [原盘](../runtime/HJYY-Dev/checks/m1d-visit/avd-final.log) · [备份清单核对](../runtime/HJYY-Dev/checks/m1d-visit/backup-final.log)
