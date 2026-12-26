# 台服 63.1.1.79 商会

静态核对 `hexm/client/service/chamber/chamber_service.py:33–89,97–188` 和 `net/entities/avatar_members/imp_chamber.py:10`。仅实表角色启用，以下请求统一由 `chamber_event(event, err, d)`（563970017）回复本人，事件名去掉 `chamber_`。

|客户端请求|参数|成功回执 d|
|---|---|---|
|chamber_find_by_no 189211087|No|No, server_level, price, price_list, rate|
|chamber_find_by_type 877681791|type_no|type_no, server_level, items，按整数 No 索引报价|
|chamber_buy 115237396|No, count, price|No, count, already_buy，当天累计购买量|
|chamber_sell 723461240|No, count, price|No, gold，本次获得铜钱|
|chamber_batch_buy 1940148432|含 No、count、price 的字典列表|空字典，维修助手整批成交或整批失败|

`ShopItemDetailNew:1080–1086,1128–1188` 卖出也传买价，每件所得为 `int(price * chamber_setting[1].sale_rate)`。仅用 `base.gold`。离线固定采用 `chamber_items.price`，价格历史只有当前一笔，涨跌率为零。未核实动态调价和全服库存算法。

`ChamberProp:19–48`、`ChamberItem:58–104`、`datam_misc:34–45` 与 `ChamberBuyPageNew:84–95,217–220,335–369` 按角色每日已购量显示余量。仅本人持久保存 `chamber_data.ts_refresh` 和 `chamber_data[str(No)].{No,buy_count_day}`。沿用 `PlayerBase:159` 默认服务器等级 1，限购取实表模式。登录或次日首次有效操作按台北时间 5 点重置，卖出不返还额度。

`stuff_consts:540,785–860` 按 `stuff_item_no_to_type` 分包。报价覆盖实表商品，成交限菜单列出的普通背包商品和[独立宝石包](tw_diamond_bag.md)商品。其他特殊背包和未显示的 10700 分类暂不结算。错误码取 `common/errcode.py:45,1420–1424`，任何失败均不扣余额、物品或限购次数。

## 本地结算与重登

- `ChamberService:62,65,89`、`NpcshopService:262` 和 `StuffService:1396` 直接传位置参数。`net/net.py:214–220` 原样转发。`common.proto:188–203` 没有声明交易号。客户端的 flag、报价和可选回调均不能充当交易号。
- 本机网关按连接串行读取。`transport/framing.py:unpack_inner` 每次只接受一个完整内层消息。以服务端连接编号和本次读入的帧序号作为存档操作键，角色锁内同一帧只执行一次。拒绝不会产生购买记录。两个独立帧即使内容一样也允许分别结算，无法判断客户端是否主动重发。
- 成交时余额、物品、购买计数和本次结果一起提交。断线导致成功回执未送达时，重登发送的本人快照已含成交结果，只确认该快照已覆盖的交易，不重复扣款或弹出旧交易成功提示。
- 独立副本的本机终端用 `@trade repeat` 对下一次成交以原键再次提交，核对同一份回执和存档版本。用 `@trade lost` 在成交后、发回执前断开，`@trade cancel` 取消。只作用于选中的当前连接，报价和未成交操作不触发。游戏聊天不能开启。
