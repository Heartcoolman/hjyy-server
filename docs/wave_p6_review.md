# Wave P6 审阅（2026-12-25）

**server-only draft**。仅用 Python、临时 SQLite 库和本机环回验证。未运行安卓原配置、独立客户端副本或实体手机，未修改原存档。
依据为[研发规范](../../hjyy-server-research/M3_WAVE_P6_SPEC.md)及台服 `63.1.1.79` 归档。P6 原锁 4 组 83 张，另补福利与弟子 8 张。补充表合计 63 组 560 张。

## 实表、调用点与修复

- 商城 `c0bfca7` 按 `MallService.buy`、`money_consts` 和八类 `mall_items_*` 扣款。1 为黑币，2000 为绑定元宝。折扣与超值限购分别写入 `buy_count_week` 和 `shop_data[13]`。缺表或满包不扣款，也不改限购。
- 交易 `5a8ba54` 按 `SaleServiceBase`、`AuctionService` 和 `peddler_*`、`market_*`、`auction_sale_*` 校验参数与批购报价。成交款由服务端托管。出价被超过时退款，到期发货或流拍退回，均防重复。
- 福利 `b25a87a` 按 `SilverBankProp` 分开两个账户的日限额和计息时间，兼容旧时间戳。基金单领和批领共用已领标记，五档福利取自 `welfare_newperson_*`，宝库只认服务端完成记录。
- 宗门 `5f13978` 依 `disciple_prop_misc`、`disciple_transfer_rule` 校验潜能。招募只在事务内执行一次，弟子可派工。旧档迁移保留绑定物品和满包时未转入的道具。
- 共享入口 `ce47695` 合并 `mall_data`、`silver_bank_data` 新旧字段。登录恢复私有摊位，按旧本金计息后入账，定时结算拍品。动态交易调用核对模块与参数，宗门包按客户端格式同步。
- `008_p6_trade.sql` 重复执行与独立建表结果一致。临时旧档重启保留礼包冷却和两账户余额，退款仅入账一次。双人环回覆盖商城、摆摊、购买、提现、重登及旁观者初始和增量隐私。

## SERVER_DRAFT_POLICY 与未开放项

- 本地推断包括元宝扣款顺序、税费取整、托管投递、钱庄按台北时间 05:00 分日计单利、基金本地解锁和返利下限。归档活动排期未完整执行。
- 台服表未覆盖本服编号或赛季已过期时，服务端使用赛季组 10、赛季 1。抽卡权重组合、保底重置、立即领卡及培养重置不返材料仍待验证。未改客户端赛季判断，入口提示待实测。
- 代币 101 和绑元直购 `rpc_shop_buy` 拒单。未开放真实支付、结缘双人审批、三尺青锋和秘宝录。系统活动 `get_auction_bid_with_flag` 仍返回空列表，玩家寄拍走独立接口。

## 本机证据

[日志目录](../runtime/HJYY-Dev/checks/wave-p6-review/) 中的 `supplements.log` 记录实表复核。分支日志为 `a-final.log`、`b.log`、`trade.log`、`c-final.log`、`d-recheck.log`，合并后定向验证见 `wiring-final.log`（141 项通过）。

首轮单测 `unit-first.log` 仅经脉测试的模拟数据库缺少摊位查询。`4a38196` 补齐该测试接口后，`jingmai-recheck.log` 单项通过，`unit.log` 全量单测 1053 项通过。

`run_e2e.py --all` 原始日志 `all.log` 共 1398 项通过，含单元 1053、集成 93、端到端及模拟客户端自检 252。看板副本 `all-board.log` 只去掉穿插的 `buff row unavailable` 告警。上一轮商城与福利核对资料保存在[原审计目录](../runtime/HJYY-Dev/checks/wave-p6-audit/)。
