# R6 修复与台服 63.1.1.79 离线预检
结论为 `server-only draft`。R1–R6 是修复前的实体手机证据。本轮只运行静态分析和本机 Python 客户端，未操作安卓或手机，未连接游戏外服。
## 一、R6 逐项核对
- 股票查询曾断线两次。Avatar.identity 内还有同名整数。按 imp_daheng_business.py:12–18 的三参数回执，imp_gifts.py:112–118 传入含 identity 的角色数据。商人、非商人和重复查询均测过。
- 重登曾被拒四次。chapter.py:35,303 仅将 beginner_treasury_task[18,19,40] 的 14 个已完成任务从主线前缀中扣除，逐项验证 tasks.pre_task/post_task，仍拒绝伪造主线。129 级存档副本和新号混写后均能重登。
- 抽卡页面 14 条异常来自 persona_drawcard_main.py:1811。按 renwuzhi_draw_card.py:216–234,1005–1010 在 p8_xingzhen.py:306–340 补全 13 池。临时库验证常驻池单抽、稀有保底和十连，用 7 号池归档开放时间验证累计保底、重登和拒绝重复领取。未新增月奖发放规则。
- 房间回执 3 次缺键。imp_cloakroom.py:48–62 的成功分支会进入 cloakroom_my_room_main.py:277,282。imp_local_queries.py:86 改发停工提示 168038，不下发空房间。馆藏榜及后续个人查询按 rank_service.py:204–220 返回不可用和原请求号。另 1 次 cloakroom_main.py:229 对离线 HTTP 空结果取长度，游戏协议不能控制该回调。
- 技能条报错发生在金陵查跨服榜后。imp_bumper_boats.py:21–24 经 slide_heading_tip_manager.py:36 把 hint_time 交给 boss_skill_tip.py:53,66–68。p11_battlefield.client_tip 统一九处提示，沿用 hp_bar_handler.py:201–204 同事件的 5.0 秒。这是离线显示选择，技能表没有时长列。
- 登出异常位于 valentine_service.py:66–68。按 avatar/__init__.py:1358 和 valentine.py:17–24 的权限 10，live.restore_p8 仅为本人补齐。attr_service.py:41–53 在角色已释放时仍会返回默认值，服务器无法保证登出回调时序。
- 9 次上马在 world.jsonl 均有 Ride 同步 41，旧日志仅查普通回包会漏计。旧档只有水用 82，陆地栏为空。ride_mainplayer.py:95–107,153 和 mount_service.py:241 要求选装。mounts.py:218 增加原因和本人提示，已验证选装 39 后上马。
- guider_manager.py:727,737–740,774 允许交错和先完成后结束。guides.Progress 按段记开始记录，切图后重新校验。两次会话的 95+14 条真实引导事件重放无拒绝，只有一次实际完成。未跳过任务门槛。
- 2040 的 navipoint[50] 起跳前距点 2.148 米，2050 原来未识别 navipoint[223]。xianyu_roof.py:59,111,177 按任务、机关、场景和终点核实两条路线，覆盖同步 20 和后续 37 次距离拒绝。另 7 次为切图迟到包，随后正常抵达。没有取消纠偏。
- 对话日志缺目标编号。附近车夫符合 spaces.s7.transportation_npc[8]，imp_npc_dialog.py:33 按 local_npc_manager.py:525,583,784 接收成对通知，不授予战斗或任务权限。2 次无效战斗目标、5 次无可触发流程、1 次距离 2.317 超出 2 和家园停工继续按原规则拒绝。
## 二、六类预检与额外发现
1. 扫描 62,405 模块、360,115 个代码对象。persona_drawcard_main.py:717,720,2406、persona_xy_lottery.py:101、renwuzhi_task_service.py:473 会下标取返利、月奖和心愿奖池。补齐 fanli_reward、draw_times、monthly_rewards，迁移 8、13、17 池的 xy_lottery[1]，保留已领进度。
   - simple_chat_panel.py:242、team_add_service.py:31、jingmai_service.py:239、jieyuan_fund_service.py:74、skill_service.py:156,223、plan_set.py:1343,1354 会调用根对象方法或读取默认方案。sync/panel_defaults.py 补五个本人容器及免费槽 1，不开付费槽。这些是防御性默认值，未观察到对应真机崩溃。
2. 核对 2,168 处回执声明，追踪 732 个可唯一定位的下游回调。imp_dummy_stat.py:20 经 dummy_stat_service.py:127 触发 damage_test_show.py:69 除零。p11_team_dummy.py:211 在不限时手停时先发经过秒数，同秒按 1 秒显示，历史仍记模式 0。imp_guild.py:891 摇钱树回调声明与形参冲突，入口已停工，无服务端发送。
3. 扫描服务端调用、参数转换和字段读取。gameplay_opening_service.py:154–173 的已读请求在残缺旧档会触发 KeyError，imp_skill_panel.py:27 逐层补 has_open。worldm.py:1050 的加载提示若非字典，imp_movement.py:12 记录拒绝并保持连接。
   - persona_base_card_float.py:327–338、persona_base_card_main.py:254、persona_collect_reel.py:501,524 的选择键按整数校验。theme_tag_service.py:93,124、yayun_jfx_exchange.py:319、character_service.py:102、mining.py:252、xingshang_service.py:403、assassination_service.py:172,239、jieyi_service.py:928–941 的数字文本在 prop_codec.decimal_int 限定转换，防止特殊字符或超长数字断线。jieyi_vote.py:147,149 的表决只收布尔值或 0、1。
   - 旧档部分写入测试另复现字段缺失。gifts.login 按 online_gift.py:18–45、hongbao.py:11 补子项，保留当日领取记录。xingdang_specials._account 按 identity.py:505 补空字段，账实不符按 trader_consts 的 152524 拒绝且不改账。b2_guild_force.restore 补本地刷新与已读记录，assassination.publish 从已付记录恢复周计数，xingshang_yabiao.escort_of 拒绝残缺押镖记录。
4. 扫到 8 个任务历史写入或删除模块共 11 处。关山、转门派、奇遇、江湖引导和支线各走所属验证器。混合写入 25 类背包、装备、主线及引导历史后运行真实重启、恢复、校验及双视角编码。另取临时副本登录，重放日志中可唯一确定的 53 种无参请求，未猜测被隐去的参数。断线抽奖回归还发现排队的推送会重用上次失败的批次。visibility.py:219,397–401 终止旧连接的后续推送，重登恢复已提交结果，连续 8 次验证仅扣费一次。
5. stuff_consts.py:785–860 对照 29,427 个模板，22,341 个使用或快捷入口候选、181 组组合。item_routing.py:115 迁移 11 类共 2,164 个模板，321 个需专用生成规则的模板禁止普通发放。430 个榜及个人查询均经 TCP 验证，242 个本服榜中 32 个有排名，210 个不可用。
   - 全量回归发现副本商店 294 的绑定剑心被误拦。avatar/stuffs.py:1415–1416,1966–1978 区分可堆叠材料和带属性的卡片，p10_inventory.STACK_TABS 按 stuff_config[34] 接收 88 个模板，204 个商品的原测试通过。全表发放测试对 321 个例外逐件检查拒绝及原包不变。
   - unknown_view 最后出现于 R5。misc.py:3998–4021、attach_view.py:365–368 指导 outfits.item_view 解析挂件。imp_stuffs.py:16、stuff_service.py:221–222,251–271 指导使用回执。已测挂件、坐骑、重复和失效物品。203087–203091、291012、291014、2230600 缺外观记录，明确报错且不扣除。
6. R1–R3 历史 33 种未知请求现均匹配注册签名。副本退出、外部邮件通知见 imp_instance.py:56、mail.py:359–417。R4 秘籍和日程经验、R5 副本回调在 R6 未再报错。R6 追踪副本面板 7/7 被识别，秘籍升级 4 次未写库对应待进阶或缺材料。106、132、136 是已读标记，不随升级强开。
## 三、测试结果与复验范围
受测主分支 `05b9543`。113 组补充表校验和指定 45 项通过。全量 2,716 项通过，含单元 2,232 项、集成 229 项、端到端和自检 255 项。耗时 1,083.129 秒，失败和错误均为 0。原始日志为 `runtime/HJYY-Dev/checks/r6-preflight/all-05b9543.log`。宗门回滚测试已改在角色锁内比对版本与存档。可在仓库根目录运行 `python3 scripts/client_preflight_audit.py --sample --smoke --traces "$B" --detail`。B 指向含五份报告和 scratch 的本机目录。只对临时拷贝运行登录和操作。原库 SHA-256 为 `36308b6a47db9a568df4e7b64d5e7f0f232e6bd4d8da38d6d2ae314909ec83f2`，前后相同。
- 430 个服务端文件中有 403 处 reply，300 处可直接比对，另查 231 个回执元组、24 处 send、38 处 sync 和 60 处 sync_event。实测解码 904 个回执，已验证的硬性检查失败数为 0。候选与明细见本机 `runtime/HJYY-Dev/checks/r6-preflight/audit-05b9543.json`。
- 本人首帧新号 175 根、旧档 188 根，旁观者分别 9 和 10 根。每份比对 4,863 个读取候选。服务端另标出 151 处根读取、80 处查表与 28 处转换供复核，含子树访问和已校验路径。动态下标、客户端类型默认值、场景条件、未开活动及未走到的回调无法仅靠静态扫描排除。R6 的 107 次离线 HTTP 失败单列。
- 真机只需先确认抽卡保底及引导、天慕雅苑停工提示与离线回调、跨服榜提示消失、陆地骑乘与两处自动飞跃、登出再登录。若对话仍异常，核对新增的目标编号和可见性记录。
