# M1c 双人同屏与移动同步

2026 年 12 月 22 日，在同一台 Mac 的两份离线安卓模拟器里，华山和云梦同时进入玄沙舵。双方能看到对方和红衣 NPC 蘭綺雲，能看见跑动、转身、停下和武器显隐。走远、返回、退出和重登后，场上都只有一名对方角色。未接入实体手机。

[华山视角](../runtime/HJYY-Dev/checks/m1c-pair/shots/42-dual-a.png) · [云梦视角](../runtime/HJYY-Dev/checks/m1c-pair/shots/42-dual-b.png) · [三份会话与截图的核对结果](../runtime/HJYY-Dev/checks/m1c-pair/pair-verification.json) · [本机自动化测试](../runtime/HJYY-Dev/checks/m1c-pair/tests-privacy.log)

![华山、云梦与蘭綺雲同屏](../runtime/HJYY-Dev/checks/m1c-pair/shots/42-dual-a.png)

## 九项验收

| 编号 | 验证内容 | 证据 |
|---|---|---|
| 01 | 两个 Python 客户端分别解码对方的更新 | [端到端测试](../tests/e2e/test_framework.py) |
| 02 | 两台安卓均显示另一名玩家和一名 NPC | [华山](../runtime/HJYY-Dev/checks/m1c-pair/shots/42-dual-a.png) · [云梦](../runtime/HJYY-Dev/checks/m1c-pair/shots/42-dual-b.png) |
| 03 | 昵称、门派、体型、模型和实际人物对应 | [选角模型表](../data/tw_school_models.json) · [存档核对](../runtime/HJYY-Dev/checks/m1c-pair/pair-verification.json) |
| 04 | 双方分别用摇杆跑动，对方位置连续变化 | [云梦跑动](../runtime/HJYY-Dev/checks/m1c-pair/shots/44-run-lantern-a.png) · [华山跑动](../runtime/HJYY-Dev/checks/m1c-pair/shots/45-huashan-b.png) |
| 05 | 快速反向、急停、待机位置保持 | [回到视野](../runtime/HJYY-Dev/checks/m1c-pair/shots/47-back-b.png) · [32 秒后](../runtime/HJYY-Dev/checks/m1c-pair/shots/48-stand-b.png) |
| 06 | 安卓看见武器变化，本机测试核对背包和余额权限 | [藏起灯笼](../runtime/HJYY-Dev/checks/m1c-pair/shots/43-run-hidden-a.png) · [恢复灯笼](../runtime/HJYY-Dev/checks/m1c-pair/shots/44-run-lantern-a.png) · [私有字段测试](../runtime/HJYY-Dev/checks/m1c-pair/e2e-privacy.log) |
| 07 | 走出视野、重新进入，只生成一次 | [走远](../runtime/HJYY-Dev/checks/m1c-pair/shots/46-out-b.png) · [返回](../runtime/HJYY-Dev/checks/m1c-pair/shots/47-back-b.png) |
| 08 | 断开清理旧实体，重登恢复位置 | [退出后](../runtime/HJYY-Dev/checks/m1c-pair/shots/49-disconnect.png) · [回来后](../runtime/HJYY-Dev/checks/m1c-pair/shots/50-rejoin-b.png) |
| 09 | 两端独立操作，合并核对三份实际连接记录 | [甲](../runtime/HJYY-Dev/checks/m1c-pair/report-a.json) · [乙](../runtime/HJYY-Dev/checks/m1c-pair/report-b.json) · [甲重登](../runtime/HJYY-Dev/checks/m1c-pair/report-a-rejoin.json) |

甲为司空渙兵，华山，门派 1、体型 1。乙为霜落妙珍，云梦，门派 3、体型 0。两组对应的选角模型为 1500 和 1502。两端的主角视角正好相反，头顶名字、角色和跑动方向与实际操作者一致。选角模型编号来自表格，未读取场景中的模型句柄。捏脸细节、时装、染色不在这次验证范围内。

## 实测数字

| 连接 | 本人位置上报通过 | 本人发出停步 | 发往本端的对方位置更新 | 对方转为停止 |
|---|---:|---:|---:|---:|
| 甲 | 46 | 4 | 28 | 3 |
| 乙 | 31 | 3 | 29 | 3 |
| 甲重登 | 4 | 0 | 0 | 0 |

81 条上报包含坐标修正。视野每 100 毫秒检查一次，只有变化才下发，因此上行和下行条数不同。乙收到的 29 次位置更新里，26 次来自旧角色，3 次来自重登后的角色。三份报告均无移动拒绝、服务端异常、重复创建或超出允许范围的旁观字段，当前地图缺失数为零。

双方首次相距 2.970。水平距离大于 11 时离开视野，距离回到 8 以内才重新出现。实测离开时为 11.682，返回时为 6.943。乙先看到甲的临时编号 3 被移除，甲重登后只创建编号 7，前后距离均为 3.937。

甲和乙分别发出 4 和 3 次停步请求。一次发生在视野外，其余 6 次从服务端收到请求到发出零速更新间隔 35.5 至 98.6 毫秒。这个间隔只统计服务端日志。最后一次停下后，乙观察到的甲在两张相隔 32.079 秒的图中保持原地。直到约 58 秒后退出，服务端没有继续推送甲的位置。甲重登后的前三维坐标和朝向与退出前相同，按日志精度为 `416.5677, 57.9207, 322.1932, 0.9405`。

### 这次修了什么

- **另一名玩家进场后躺在地上。** [修复前](../runtime/HJYY-Dev/checks/m1c-pair/shots/03-first-peer.png)和[修复后](../runtime/HJYY-Dev/checks/m1c-pair/shots/06-life.png)由安卓观察本机模拟角色。当前场景只支持活人。为避免缺失血量被渲染为倒地，给旁观者的首次创建消息另加恒定的 1/1，真实血量只发本人。固定值不写存档，死亡、复活另行实现。
- **安卓松开摇杆后仍可能补发坐标。** [移动状态](../src/hjyy/services/visibility.py)区分省略速度、零速和正速度。收到停步后最多 0.6 秒，距停步点不超过 2 个水平单位且朝向变化不超过 0.35 弧度时，继续接收尾部坐标并保持停止。明显转向、超出距离或显式正速度可以立刻恢复移动。缺少结束事件时，静默 0.6 秒后只发一次停步。上述数值是本机实验参数。
- **武器显隐需要通知具体字段。** [属性投递](../src/hjyy/sync/live.py)按字段发送 `equip_views.hide_weapon`，用相同路线两次跑动确认云梦手里的灯笼确实变化。对方创建时只收到昵称、等级、门派、体型、武器显隐和固定生存标记。三次会话里共 4 次真实血量变动只发给本人。
- **公开等级与私有余额共用同一个父字段。** 用临时数据库测试同时修改等级、背包和 `base.gold`。本人收到三项，旁观者只收到等级。只改余额后，旁观者下一条变更仍是公开的武器显隐。重登后本人余额为 700、堆叠数为 4，另一端快照没有余额或背包。单客户端另测负数、布尔、超范围整数和小数，失败时等级也不变。安卓未注入测试物品或余额，未验收钱包或背包界面。

## 在这台 Mac 复测

进入 `./hjyy-server`。原始模拟器保持关闭。现有两份独立副本已建好，可先只读检查。仅在首次准备、原模拟器已关机且副本目录不存在时需要 `python3 -B scripts/prepare_pair.py`。创建程序遇到已有副本会退出。

~~~sh
python3 -B scripts/prepare_pair.py --check HJYY-A
python3 -B scripts/prepare_pair.py --check HJYY-B
~~~

在三个终端分别启动以下三个前台进程。服务端仅监听 `127.0.0.1:19001`，不能同时运行其他同端口实验服。

~~~sh
python3 -B scripts/serve_lab.py --pair
bash scripts/emulator_offline.sh boot-window a
bash scripts/emulator_offline.sh boot-window b
~~~

等两个安卓桌面均已就绪，在第四个终端依次检查、准备本机映射、启动应用。每步通过后再继续。这里的 `a` 和 `b` 必须保留，省略会选择原单人模拟器。

~~~sh
for device in a b; do
  bash scripts/emulator_offline.sh check "$device" &&
  bash scripts/emulator_offline.sh bridge "$device" &&
  bash scripts/emulator_offline.sh play "$device" || break
done
~~~

取消离线公告重试，选本地开发服。甲使用 `test_user_001` 选华山，乙使用 `test_user_002` 选云梦。服务端终端输入 `@status` 获取本次实际编号。通过 `@as <编号> @tp home` 让甲回出生点，`@as <编号> @tp side` 让乙站旁边。`@weapon 1` 隐藏武器，`@weapon 0` 恢复。两人同时在线时，给角色的指令都需要前缀 `@as <编号>`。编号会随重登改变。

只开一台安卓时，乙可以由 `python3 -B scripts/lab_peer.py` 代替。该脚本只连本机双人实验服，使用乙的测试角色。输入 `walk`、`turn`、`stop`、`far`、`side`、`quit` 检查移动和进出。不要与乙的安卓角色同时登录。

先退出两个游戏，再执行以下两条命令，随后关闭两个窗口，在服务端终端输入 `@quit`。检查指定会话可用 `python3 -B scripts/emulator_report.py --pair --session <本地会话编号>`。省略编号只看最后一条连接。

~~~sh
bash scripts/emulator_offline.sh unbridge a
bash scripts/emulator_offline.sh unbridge b
~~~

## 隔离与遗留问题

双人实验库位于 `runtime/HJYY-Dev/m1c-server/data`。首次取单人实验库的副本，此后独立保存。两份安卓测试盘在 `runtime/HJYY-Dev/m1c-avds`。最初复制时漏了冷启动标记，安卓重建了空白测试盘。发现后在启动游戏前退出，从原盘重新制作副本并加入启动前检查。缺少标记、指向副本外的底盘或与原盘同一文件都会阻止启动。

实验结束时已将两个测试角色恢复为 1 级、100 血、显示武器，分别站在出生点和旁边。双人库完整性检查通过。两个应用、模拟器与服务端均已退出，映射已移除。原有 12 份配置、程序或存档文件，6 份原始模拟器磁盘文件和备份清单的 11 项均通过校验。

[双机本地连接](../runtime/HJYY-Dev/checks/m1c-pair/both-local.log) · [甲移除映射](../runtime/HJYY-Dev/checks/m1c-pair/unbridge-a.log) · [乙移除映射](../runtime/HJYY-Dev/checks/m1c-pair/unbridge-b.log) · [原文件](../runtime/HJYY-Dev/checks/m1c-pair/protected-final.log) · [原盘](../runtime/HJYY-Dev/checks/m1c-pair/avd-final.log) · [备份](../runtime/HJYY-Dev/checks/m1c-pair/backup-final.log)

三份会话去重后仍有 45 种未实现的远程调用，其中 5 种没有确认名称。甲和甲重登均观察到 12 次客户端脚本异常上报，乙运行中最多观察到 13 次，结束时滚动日志还保留 12 次。三份摘要都没有致命信号。补丁版本的两处记录分别为 63.1.1.79 和 0.0.0.1，原样保留。这些仍需单独处理。

[甲客户端摘要](../runtime/HJYY-Dev/checks/m1c-pair/a-health.log) · [乙客户端摘要](../runtime/HJYY-Dev/checks/m1c-pair/b-health.log) · [甲重登摘要](../runtime/HJYY-Dev/checks/m1c-pair/a-rejoin-health.log) · [单人基线](m1_framework.md) · [完整测试报告](test_report.md)
