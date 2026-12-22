# M1d.02 同图定位、速度检查与位置纠正

本页保留早期离线实验的复现记录。旧场景和衣柜只在独立回归测试中使用。当前实验服以[台服归档字段和验证边界](tw_contracts.md)为准。

2026 年 12 月 22 日，两台隔离安卓模拟器在玄沙舵完成同图定位、越界、返回、重启与重登。使用 `--travel` 模式和独立测试库。这轮没有切换地图。

[华山新位置](../runtime/HJYY-Dev/checks/m1d-position/shots/04-first-position-a.png) · [云梦看华山](../runtime/HJYY-Dev/checks/m1d-position/shots/04-first-position-b.png) · [越界后停下](../runtime/HJYY-Dev/checks/m1d-position/shots/09-boundary.png) · [用摇杆返回](../runtime/HJYY-Dev/checks/m1d-position/shots/10-back-in.png) · [四次连接核对结果](../runtime/HJYY-Dev/checks/m1d-position/travel-verification.json)

## 怎么复测

沿用[双人实验的两份安卓副本和设备参数](m1c_pair.md)。在服务端根目录执行 `python3 -B scripts/serve_lab.py --travel`。首次会从已存在的双人实验库复制数据，保存到 `runtime/HJYY-Dev/m1d-server/data/hjyy.sqlite3`。日常库、M0、单人 M1 和 M1c 双人库仍在原处。原来的单人和双人命令继续使用各自的数据库和移动规则。

服务端终端输入 `@status` 查当前编号。以下例子假设华山为 3，云梦为 5。角度使用弧度，省略时保留原朝向。输入顺序为 X、高度 Y、Z，和小地图上的两位显示坐标不同。坐标命令仅在本机定位实验服的终端启用。

~~~text
@as 3 @tp 414.25 57.75 321.5 0.92
@as 3 @tp 409.5 57.35 317.55
@as 3 @tp 416.568 57.921 322.193 0.94
@as 5 @tp 418.4 58.22 325.65 -2.63
@status
@as 3 @tp home
@as 5 @tp side
~~~

关闭游戏、移除两份端口映射并在本机终端退出。用 `python3 -B scripts/emulator_report.py --travel --session <会话编号>` 查看一次连接。`local_relocation` 表示本机定位请求已发出，`checked_position` 是校验通过的客户端上报，`position_correction` 表示已向本人发回上次确认的位置。界面与实际存档另用截图、数据库核对。

## 范围与规则

[场景表](../tests/fixtures/world.json)里的 `movement` 按地图编号索引。地图 74 的**本机测试范围**为 X 400 至 433，Y 50 至 66，Z 308 至 341。边界包含在内。出生点和预设目标必须在范围内。当前还没有完整的碰撞、坡度、水深或导航数据，范围内的任意点未必可以站立。优先用已走过的地面点。地图范围、速度和容差都属于本机试验参数。

- [移动规则](../src/hjyy/services/movement.py)按服务端经过的时间计算三维位移。每秒恢复 10 个单位的允许距离，最多保留 4 个单位。每次成功移动按实走距离扣减。省略速度、填零或更换客户端时间值都不能扩大这个距离。每次上报的速度还必须在 0 到 10 之间。
- [定位操作](../src/hjyy/services/runtime.py)与普通移动共用角色锁。无效目标不会改变角色。消息发送失败时保留原位置。成功定位后只留 0.5 个单位给地面微调，减少迟到的旧坐标把角色拉回去的机会。没有已确认的跨图序号，不能据此断言能识别所有旧包。
- [普通移动](../src/hjyy/entities/player_avatar.py)先检查会话、实体、场景、数值和距离，通过后才修改坐标。拒绝越界或超速时，仅向本人纠正，连续纠正至少相隔 0.25 秒。错误身份不会收到坐标。无效位置不写入旁观者消息或存档。
- 传送后 0.6 秒内，客户端落地微调与目标的水平距离不超过 0.15、朝向差不超过 0.35 弧度时，更新位置并维持零速度。主动移动和实际转向仍能重新开始。服务端只控制下发位置和速度，跨一段距离时客户端仍可能播放过渡动作。

## 实测记录

| 连接 | 通过的上报 | 成功定位 | 越界拒绝 | 发回纠正 |
|---|---:|---:|---:|---:|
| [华山首轮](../runtime/HJYY-Dev/checks/m1d-position/report-a-first.json) | 57 | 4 | 9 | 5 |
| [云梦首轮](../runtime/HJYY-Dev/checks/m1d-position/report-b-first.json) | 4 | 1 | 0 | 0 |
| [华山重启后](../runtime/HJYY-Dev/checks/m1d-position/report-a-return.json) | 8 | 3 | 0 | 0 |
| [云梦重启后](../runtime/HJYY-Dev/checks/m1d-position/report-b-return.json) | 16 | 4 | 0 | 0 |
| 合计 | 85 | 12 | 9 | 5 |

**无效定位。** 在[本地控制台记录](../runtime/HJYY-Dev/checks/m1d-position/commands.jsonl)中，X 超界、高度超界、非数字坐标和无穷朝向共 4 条命令被拒。前后两人的坐标、朝向、可见列表都没变。这 4 条命令与上表的 9 次摇杆越界分别计数。华山传送到远点后从[云梦视野消失](../runtime/HJYY-Dev/checks/m1d-position/shots/06-out-b.png)，回来时[只出现一次](../runtime/HJYY-Dev/checks/m1d-position/shots/12-shot-b.png)。

**摇杆越界。** 华山在 `far` 点继续往前跑，持续越界产生 9 条被拒绝的上报。5 次纠正都发送最后确认的位置 `428.8373, 59.7750, 340.5043`。松开摇杆后，上报位置与纠正点相距不到 0.05。反向推动摇杆后，角色正常走回测试区内部。没有给安卓伪造超速消息，超速和短时间累计位移由独立 Python 客户端测试。

**重登。** [关服前存档](../runtime/HJYY-Dev/checks/m1d-position/db-a-first.json)和[重启后华山视角](../runtime/HJYY-Dev/checks/m1d-position/shots/17-after-restart-a.png)、[云梦视角](../runtime/HJYY-Dev/checks/m1d-position/shots/17-after-restart-b.png)都能对应到相同两名角色。双方水平坐标与朝向没有变化，高度各差约 0.0000038。首轮云梦落地后出现约 0.021 的水平微调，传给旁观者的速度曾短暂缺省。修复后重放同一落点，记录的落地更新均为零速，随后云梦用摇杆正常走动。[落地后](../runtime/HJYY-Dev/checks/m1d-position/shots/19-ground-only.png) · [复原画面](../runtime/HJYY-Dev/checks/m1d-position/shots/20-finished-a.png) · [最终定位库](../runtime/HJYY-Dev/checks/m1d-position/db-a-return.json)

四次连接没有服务端异常、重复创建、可见顺序异常或未授权的旁观者字段。每次都观察到 12 次客户端脚本异常上报，未见致命信号。四次合并有 41 种未处理调用，其中 1 种名称待确认。样本与 M1c 不同，不能按总数变化推断修复了多少种调用。

[首轮华山日志摘要](../runtime/HJYY-Dev/checks/m1d-position/a-first-health.log) · [首轮云梦](../runtime/HJYY-Dev/checks/m1d-position/b-first-health.log) · [重启后华山](../runtime/HJYY-Dev/checks/m1d-position/a-return-health.log) · [重启后云梦](../runtime/HJYY-Dev/checks/m1d-position/b-return-health.log)

**数据保护。** 双人定位实验结束，华山回到出生点，云梦回到旁边。模拟器映射已移除，两个游戏、模拟器和服务端均已退出。13 份受保护文件、6 个原模拟器磁盘文件、备份清单中 11 项均通过校验。

[本机连接](../runtime/HJYY-Dev/checks/m1d-position/both-local.log) · [甲清理](../runtime/HJYY-Dev/checks/m1d-position/unbridge-a.log) · [乙清理](../runtime/HJYY-Dev/checks/m1d-position/unbridge-b.log) · [原文件和存档](../runtime/HJYY-Dev/checks/m1d-position/protected-final.log) · [原盘](../runtime/HJYY-Dev/checks/m1d-position/avd-final.log) · [备份](../runtime/HJYY-Dev/checks/m1d-position/backup-final.log)
