# 台服 63.1.1.79 礼包及登录查询（部分离线安卓 verified）

手机原始请求见 phone-play/repair/before-*.jsonl。声明和调用数取自 rpc_catalog_full.json。
两张二进制表通过原导出器全量读取，mall_items_gift 在 index171#54，online_gifts 在 index45#10。

* common/property_define/avatar/mall.py:139 按 id 检查 can_be_free 和 ts_gift_fetch[id]。
  shop_item_detail_new:814 免费按钮仅传编号，jianghuli_reward_model:13–34 按该行展示 stuff_no。
  text_msg[108816] 另列使用江湖礼。每次仅发该行一个未拆封礼包，锁至当前秒加 free_cooldown。未实现开箱、付费和购买次数重置。
  stuff_items 的 related_box_num 与预览 item_box 各指不同奖励，领取时均不展开。
  mall_service:127,308–384 的 try_refresh 无同名回调，仅清过期锁。领取回 rpc_mall(fetch_gift,err,{id:{ts_gift_fetch:秒}})。
* avatar/online_gift.py:24–45 检查 fetched_gifts 的整数键和 online_time（秒）达到表中分钟数乘 60。
  ts_day_refresh 是下个界点，ts_last_cal 是最近结算秒。登录先设当前秒，不计离线时间。
  online_gift_service:22,28,37 监听 E_DAY_CHANGE，signin/sign_service:26–35 用 get_next_time(0,0) 后延迟 3 秒通知。
  按这一事件的午夜界点结算，时区沿用本服 UTC+8。:44–54 读取 refresh_config[1] 的 05:00 发另一事件 E_DAY_CHANGE_REFRESH。
  online_award_id 对应 rewards 6001–6005，含子奖励 55199。用现有日常发奖事务。online_gift_service:63–121 回 rpc_online_gift(fetch 或 refresh,err,{})。
* bank/silver_bank_service:15–57、jieyuan/jieyuan_fund_service:21–47,135 和 imp_bank:14 都读 silver_bank_data。
  仅刷新本地空账户显示。前者回 rpc_silver_bank(refresh,err,{})。已开户或有余额的侠缘基金仍用 rpc_jieyuan_fund_back 回未开放。
  利息结算、存取、侠缘开户均未开放。xingshang/daheng_business_service:28,45,134 的股票事件为 trader_consts:81 的 2。
  缺行情服务，按 imp_daheng_business:14 和 errcode:27、text_msg[6] 回未开放。
* auction_consts:18,52–59 与 auction_service:84–93,125,220 读事件 3 的 data.flag 和 auctions。
  festival_bag_consts:45 与 festival_service:435,475–513 读事件 5 的红包字典。离线服无挂牌和在发红包，均为空。
  festival_service:532–563、festival_bag_show_tip_handler:348–360 按 refresh_config 检查日界。
  仅更新 avatar/hongbao.py 的 hongbao_refresh_time 与每日收发计数，无独立回调。界面另查 mentor.hongbao_refresh_time，
  当前 MentorProp 未找到该字段，不补造。拍卖、发抢红包未开放。
- 离线安卓独立副本 verified。daily-gifts.png、daily-first.png 和 bag-check.png 可见一次领取初中高三种免费江湖礼，刷新间隔为 1、3、7 天，背包各一个。wardrobe.png 为钱庄，steps-play/protocol.jsonl 记录钱庄与侠缘账户查询。未验证开箱或实际存取。
- 10 分钟在线礼包 verified。三次复制同一安卓副本继续登录，自然累计 10 分钟。online-ready.png、online-received.png、online-bag.png 以及 plans-play/protocol.jsonl 记录按钮可领、回执和背包材料 ×10。后续档次待实测。

## 侠缘空账户重复刷新（server-only draft）

- 实体手机 `phone-play/market/before-protocol.jsonl` 两次会话各 271、614 轮。第 178–185 行可见两次钱庄及侠缘请求和回包。每次侠缘回包到下次钱庄请求的间隔中位数分别约 78、80 毫秒。
- 台服 `jieyuan_fund_service.py:96–103,135–141` 仅在成功时派发 E_JIEYUAN_FUND_REFRESH。`bag_new/bag_main.py:398,1341–1343,808–813` 收到该事件后重发两条请求，再读属性判断红点。
- `bag_new/money_shop.py:166–170,217–229,231–267,379–383` 从属性读钱庄数据并检查侠缘开放状态。离线兼容处理为未开户且本金、利息均为空时仅同步已有属性，不派发侠缘成功事件。银钱庄回包不变。待复测打开背包并切换钱庄时的请求次数。
