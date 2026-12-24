# 金陵试玩服本地元宝直购

- 台服 63.1.1.79，HD/bin_table/index88#54 charges 全 45 行、index56#2 charges_const 全 1 行。ChargeService.get_charge_infos:421 选 type=0，charge_main_new.py:154/322 展示 name 和 normal_give。本版 6 档均 first_give=normal_give。没有单独的首充倍率。
- ChargeService._try_buy:241–288 请求 rpc_get_privateparam(product_id)。rpc_privateparam:323 收成功会调 SDK，故试玩直接用 imp_charge:10、ChargeService.on_server_event:395 和 rpc_charge:352 的 charge 成功事件。先提交、同步本人余额，再提示。无第三方请求、支付令牌、订单、收据或真实账单。
- 仅 jinling_trial 独立库有效。测试约定为将表内 gold 和页面明示的 normal_give 合并计入 base.diamond。赠量是否绑定没有台服结算证据，此约定不解释为正式服规则。未模拟充值累计、活动返利、首充礼包、月卡、基金或其他品类。
- 单参没有订单号。按 charges_const[1].charge_interval 三秒在角色锁内限制重复提交，间隔内不二次发放；跨窗口视作新点击。时间只在本服保存，不同步给客户端。
