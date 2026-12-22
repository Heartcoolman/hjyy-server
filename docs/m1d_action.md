# M1d.05 和 M1d.06 跳跃、落地与中断

本页保留早期离线实验的复现记录。旧场景和衣柜只在独立回归测试中使用。当前实验服以[台服归档字段和验证边界](tw_contracts.md)为准。

在两份安卓模拟器副本中，华山和云梦都能原地起跳，对方能看到高度变化。观察者画面里的人物仍像在跑步。翻滚的真实启动信号和旁观姿态尚未确认。下面分别记录安卓画面、本机回放与测试指令，三者分开验收。

## 实验记录

最早两次点击轻功按钮时，画面提示[气力值不足](<../runtime/HJYY-Dev/checks/m1d-action/shots/02-foot-0-a.png>)。定位实验服按[场景表](../tests/fixtures/world.json)中 `actions` 的测试行给玄沙舵本人补齐 `attr.QINGGONG_VALUE`、`jump.JP` 和恢复字段。上限和初值都设为 1000。本次没有加入持久气力、收费、离线恢复或冷却结算。

| 实测 | 本人 | 旁观者 |
|---|---|---|
| 华山起跳 | [气力读数和动作](<../runtime/HJYY-Dev/checks/m1d-action/shots/08-tap-a-0-a.png>) | [云梦视角](<../runtime/HJYY-Dev/checks/m1d-action/shots/08-tap-a-0-b.png>) |
| 云梦起跳 | [本人画面](<../runtime/HJYY-Dev/checks/m1d-action/shots/07-tap-b-1-b.png>) | [华山视角](<../runtime/HJYY-Dev/checks/m1d-action/shots/07-tap-b-1-a.png>) |
| 华山落地 | [本人画面](<../runtime/HJYY-Dev/checks/m1d-action/shots/11-signal-a-2-a.png>) | [云梦视角](<../runtime/HJYY-Dev/checks/m1d-action/shots/11-signal-a-2-b.png>) |
| 云梦落地 | [本人画面](<../runtime/HJYY-Dev/checks/m1d-action/shots/12-signal-b-2-b.png>) | [华山视角](<../runtime/HJYY-Dev/checks/m1d-action/shots/12-signal-b-2-a.png>) |

在本地记录中观察到 `rpc_jump_state_change` 的起跳 305、可选下落 1073、落地 2081 和空闲 0。两段样本不足以解释连跳、翻滚或其他姿态。仅收到 `rpc_server_jump_cost_by_roll` 时记录待核项，不推断翻滚或扣费。`jump_change_land_state` 单独记录，不能直接确定落点。

## 存档和可见位置

1. [起跳](../src/hjyy/services/airborne.py)后复制当前场景的身体，移动校验和旁观推送使用这份临时位置。定时保存、断线与关服继续读取最近一次安全的主图角色。访客落地不会覆盖主图坐标。
2. 必须已离地，收到落地信号，且连续两条通过校验的位置都带有接近地面的高度，两条高度差不超过 0.08。两条样本可早于落地信号。允许的地面高度差取 1 与 `0.15 + 水平距离 × 0.25` 中较小者。动作回调自带的目标位置不参与落地。
3. 最长等待 4 秒。取消或超时先恢复地面、结束动作，再通知本人。恢复后 1 秒内拒绝迟到的悬空坐标。成功切图清除旧场景的高度限制，同图传送保留这一保护。
4. 位置消息发送最长等 5 秒。超时或中途取消会断开该连接，释放角色锁。单条同图传送在入队前被拒绝时，位置和可用连接都保持原状。真实套接字故障由传输层关闭。

以上阈值适合本机小范围单跳，未覆盖悬崖、上下层平台和完整地形。没有地图碰撞数据时不能据此推断任意位置可以落地。

## 离线复验

[华山记录](<../runtime/HJYY-Dev/checks/m1d-action/report-a-signal.json>)和[云梦记录](<../runtime/HJYY-Dev/checks/m1d-action/report-b-signal.json>)各提取一次原地跳，转换成[匿名样本](../tests/fixtures/standing_jumps.json)。只保留相对毫秒、四位小数的位置和朝向、动作名与状态值。未记录的回调位置和高度使用零占位。两个样本合计 17 个位置包。一个先报地面位置，另一个先报落地信号。两人均接受所有样本，重登位置和朝向与最后一次上报一致。

[动作事件](../src/hjyy/services/actions.py)只对启用定位检查的 Python 模拟连接发送本地事件 900002。本人和当前视野内的玩家按序接收。中途加入只获取当前阶段。断开、移出视野或换图后不补播旧动作。测试终端必须显式传入 `Console(world, test_actions=True)` 才能运行 `@action roll` 或 `@action cancel`。半秒翻滚仅用来验证开始、结束和取消，安卓终端不开这个选项。

~~~sh
PYTHONPATH=src:. python3 -B -W error::ResourceWarning -m unittest -v \
  tests.e2e.test_actions tests.e2e.test_jump_replay tests.unit.test_airborne \
  tests.e2e.test_airborne tests.e2e.test_visits tests.unit.test_transport
~~~

[41 项动作、跨图及传输回归](<../runtime/HJYY-Dev/checks/m1d-action/action-bounds-2.log>)包含暂停本人回包时的旁观状态、跳起后中断、跨图立即上报、超时后重登和迟到坐标。全部使用本机临时库。新增逻辑的安卓验证单列在连续游玩记录中。
