# 金陵手机会话 63.1.1.79

依据为 rpc_catalog_full.json 的声明及调用点、下列归档字节码和 phone-play/repair 内本地证据。断开时 unhandled_totals 记录 45 种 144 次，unknown_rpc 只取样 78 行。未开放的玩法不补进度、排名、奖励、商品或天气。
- IGateService.traceroute[7] 与 IGateClient.traceroute[15] 均用 common.TraceRoute。回传本次客户端发送时间，不连接任何地址。YunyingService:166、SDKManager:438、GiftCharge:144 为单向遥测，本地只计数。
- PlayerAvatar:192、SyncMainPlayer:79、SyncBase:259。安卓实收 call_other_clients(rpc_name, args, kwargs) 传 client_sync，data 为单字典列表。tw_sync_events 的 ChangePos、Run、RunStop 为 0/16/17。只让同场景订阅者收到服务器位置和跑停事件。SyncRun:11/15 不取额外参数。不转发任意方法或坐标。
- TriggerSceneIn:173 为场景通知，按当前场景校验。imp_rpc_helper:30 为天气附带 callback_id，imp_weather:17 的 E_WEATHER_RESULT=1 回服务器当前天气集合。无动态天气时不推算天气。
- AttrService:83 接收生活属性字典。imp_forces:130、imp_rank:33、guild_battle_service:119/379、imp_*lunjian_post_season:11 和 FairLunjianPostSeasonData:15 接收名人堂、赛季、下轮、季后赛数据。独立库未办赛，无战队和场次。
- HomelandWorldService:114/210/624/949 通过 home2022_do_event 的 E_HOME2022_SALE_INFO=2031、E_HOME2022_LOTTERY_STATUS=2038 查询可售宅地和登记。imp_guild_home:134 与 GuildHomeHandler:339 接收停止离线工作回执。没有在途工作，不做结算。
- NpcCollectionService:35/77 用 E_FIND_ALL_NPC_COLLECTIONS=6 与 local/database。WorldEventService:22、AirDropService:144 接收进行中事件及空投的字典。ZhenfaSkillService:104/248 用 E_OP_GET_BENEFIT_EVENT=11 与 benefit_events。
- CloakroomService:201/535/617 查询本人展厅。imp_equips:50 取好友衣柜事件列表。MentorService:147/213 依 E_PULL_RECRUITMENT=1 和 filter 取招募。独立服没有跨服列表。
- imp_cc:80/168/182、imp_video:42。独立服不接入直播和论坛，推荐与关注列表为空。radio_consts.EVENT_GET_RADIO_INFO=20，ERR_RADIO_NOT_OPEN=110280。ChargeService:288/323/395 通过 rpc_charge 的 privateparam 事件返回 ERR_CHARGE_BAN_PAY=259180。仅金陵独立试玩服按 [本地元宝直购](jinling_charge.md) 处理六档，均不触发支付。
- 另在安卓重登选角页实收 face_info_fetch_avatar_data(bytes)。FaceService:527/533、Account:160、face_local_entity:30、face_mixin:175 通过 _id 和 face_data 读取本服本人创角时的 face_info 原始字节。无有效面容时客户端跳过空字典。只查角色列表，不选角或写入登录时间。
- 实机副本「打探消息」交付后新请求 message_board_get_msg(bytes)。message_board_service:39/50/126 和 message_board_main:235/241 以 fenzhi_task 加任务号查询。message_board_consts.EVENT_GET_MSG=2，E_OK=0。独立库无留言，按 message_key 原键返回空 msg_data 列表。其他留言板未开放。
- 另在金陵挂机实收 gesture_sync(bytes,dict)。IdlePlay:497/513/606 只同步 Gesture 30 的 special_idle 和 relax_long_action 起止，限定模式与整数种子，拒绝客户端指定动画资源。
