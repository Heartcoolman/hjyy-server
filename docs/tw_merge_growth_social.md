# 五分支合并与台服安卓复测

2026-12-23 在 main 依次合入潜能、扩容、玩具、好友分组和 Web GM。代码复测版本为 f98543b。
以下链接指向本机隔离副本的证据。游戏只走本机回环。台服 63.1.1.79 的补丁信息仍标作 0.0.0.1。未使用实体手机。

## 自动化与合并边界

- [货币修复前](../runtime/HJYY-Dev/checks/merge-five/edge-before.log)和[修复后](../runtime/HJYY-Dev/checks/merge-five/edge-after.log)对照，元宝不触发方案检查，负数仍被拒绝。玩具合并保留潜能校验，增加玩具包校验。
- 合并后 Web GM 旧测试仍预期无潜能，改为检查默认方案和 68 级的 196 点。最终[分类测试](../runtime/HJYY-Dev/checks/merge-five/unittest-merged.log)通过 731 项，[pytest](../runtime/HJYY-Dev/checks/merge-five/pytest-merged.log)通过 747 项及 804 个子测试，不相加。

## 安卓画面与存档

- 通过本机 Web GM 接口执行 68 级预设，四步成功。安卓显示 10 万铜钱、[玉珀 5 个与心得丹 10 个](../runtime/HJYY-Dev/checks/merge-five/shots/29-items.png)。未检验网页布局。
- [体加两点](../runtime/HJYY-Dev/checks/merge-five/shots/23-confirm.png)后气血上限从 8950 到 9010，首次免费洗点恢复 196 点。花 10 万铜钱开方案二，劲加一点，[重登后仍余 195 点](../runtime/HJYY-Dev/checks/merge-five/shots/98-plan-reloaded.png)。第三方案、经验兑换和付费洗点未在安卓复测。
- 另用调试余额补到 10 万。[普通包](../runtime/HJYY-Dev/checks/merge-five/shots/35-expanded.png)从 40 到 45 格，[装备包](../runtime/HJYY-Dev/checks/merge-five/shots/39-equipped.png)从 30 到 35 格，各扣 3 万。
- [首次宝石包报价](../runtime/HJYY-Dev/checks/merge-five/shots/42-gems-cost.png)为 100 万，修复前只扣 3 万。台服 avatar/stuffs.py 第 643 至 659、712 至 716、766 行显示宝石包继承普通包的计价起点。容量用 stuff_config 第 6 行，价格从第 2 行的 40 格起算。首次取 stuff_conf_expand 第 33 行，每格 20 万。
- 另复制本轮测试库，仅在[新副本](../runtime/HJYY-Dev/checks/merge-five/fixture.log)预置 200 格和 100 万铜钱。[报价](../runtime/HJYY-Dev/checks/merge-five/shots/103-confirm-price.png)与实扣一致，再次购买[提示余额不足](../runtime/HJYY-Dev/checks/merge-five/shots/105-poor.png)，[容量保持 205 格](../runtime/HJYY-Dev/checks/merge-five/shots/106-gem205.png)。
- 红绣球 319510 从普通包[收入四时风物](../runtime/HJYY-Dev/checks/merge-five/shots/32-collected.png)，重登后[奇物页可见](../runtime/HJYY-Dev/checks/merge-five/shots/107-toy-return.png)。未触发清红点请求，存档仍有通知。
- 好友页创建、改名成功。首次排序报参数错误。friend_util.py 第 59 至 64 行、friend_list_all.py 第 128 至 157 行及 friend_list_group.py 第 211 至 217 行表明排序包含四个系统组。补齐混合排序后[安卓提示成功](../runtime/HJYY-Dev/checks/merge-five/shots/87-sorted.png)。
- Python 模拟端发出好友申请，安卓同意并编辑分组。成员已写入，原界面未立即刷新，[重新打开后可见](../runtime/HJYY-Dev/checks/merge-five/shots/93-reopened.png)。[删除另一个空组](../runtime/HJYY-Dev/checks/merge-five/shots/95-removed.png)后成员保留。
- [首次会话](../runtime/HJYY-Dev/checks/merge-five/first-report.json)和[复测会话](../runtime/HJYY-Dev/checks/merge-five/retest-report.json)未见服务端异常、字段和顺序问题，仍有未实现调用。复测加载时[客户端原生崩溃一次](../runtime/HJYY-Dev/checks/merge-five/exits.log)，重试成功，原因未定。
- [两份副本的最终记录](../runtime/HJYY-Dev/checks/merge-five/verified-state.log)和[原有 14 份数据库校验](../runtime/HJYY-Dev/checks/merge-five/database-check.log)已核对。
