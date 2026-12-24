# 台服 63.1.1.79 序章

## 断线恢复

台服 `imp_tasks` 对已删除实例会提前返回。收到本次进场的 `loading_completed` 后，如果本人的交付还有未发送结果，只用登录快照和当前任务的 `task_event_from_server` 恢复界面。沿用接取事件 7970002，不播放过期动画，不重放删除，不再执行发奖。发送成功后按原操作号记录已投递。

独立副本的本机终端可用 `@chapter interrupt rollback` 或 `@chapter interrupt lost`，只对本次连接正在追踪的序章实例有效。`rollback` 在真实奖励已写入事务草稿时中断，`lost` 在提交成功、发送奖励通知前中断。两者均断开该连接。`@chapter interrupt cancel` 撤销未触发的演练。这是本地故障复测，客户端消息和聊天指令无法设置。

安卓首轮交付后曾残留旧行。按 `avatar/tasks.py:199`、`TaskService:101–111` 和 `NewWorldTaskPanel:845–875`，本人追踪值应是前后两个实例号。存档仍只保存当前实例，登录发空前项和当前项，交付过渡帧带上刚结束的前项。
`imp_tasks._data_modify:73–77,110–120` 遇到已不存在的实例会直接返回。`TaskService:258–271` 收到完成态 4 时清理旧状态。一次结算提交成功后，同一有序批次先投影完成态，再通知删除，最后移除实例并同步奖励。过渡帧不写入存档，和最终帧一起按本人视角回放核对。

- `xinshou_info[school]` 和 `chapter_task_end_no[15250]` 给出 15229 至 15250。逐段取 `tasks.post_task`，按 `school_no` 选择并反查 `pre_task`。九个有新手入口的门派各有 26 步，场景 74。未给第十门派套用其他入口。
- `TaskService:501,551` 要求本人的实例号，INIT=2 才能接，DOING=3 才能交。新实验副本在已加载场景中接取和追踪序章，无需控制台指定进度。自动接续属于本地服选择，保留旧实验服手动入口。`task_const:548–552` 事件与 `imp_tasks:324–392` 的按钮回包先读属性再通知，重播不发奖。
- `task_checker:135–173,187–203,230–253` 按怪物模板号累计、到点、结束动画、事件互动及触发区分别判断。`state_open_finish_dialog:36–44` 抵达后发 finish_task_position，`state_navigate:656–663` 目的地没有专用容差。本服用 `npc_navigate[1].find_npc_radius` 作为到点容差，属于本地选择。触发区独立取 s74.trap 的 XZ 半径和高度。
- `LocalNpcManager:191–208,501` 在客户端创建本人的事件目标，`npc_interaction:253–263` 交互后只发 try_finish_task_event(tid)。匹配事件号、场景、位置和本人未完成目标。`NpcManager:20,405–423` 默认交互半径为 5，`binary_event_npc:31–38` 将完成状态读作 0 或 1，`imp_tasks:349–356` 回传成功位、错误码、实例号和 task_no。未将客户端本地物体复制为全服人物。
- `misc:818–831` 区分接取、完成和滑动对话。滑动对话按触发区事件打开，不假定还要发送 finish_npc_dialog。`task_const:347–348` 区分任务结束动画 1 和接取动画 2。客户端 `TaskService:1318–1328` 上报结束回调。
- 奖励按任务行读取 gold、exp、reward_stuffs_no/num 和按门派排列的 reward_stuff_by_school_no/num。15252 发 315000、316001 各 30，15237 和 15240 给华山 101172、103172、104172。15250 的 rewards[112094] 只给固定物品 3391049 一件。只支持核实过的固定奖励，整次交付失败回滚。
- 50606、15246 的 `finish_space_no=74` 和 `finish_space_position` 指向同一张地图内的两个剧情位置。按 Avatar:131 和 PlayerAvatar:247 的 `on_transform_updated(pos, yaw)` 回调执行。表中没有方向值，沿用角色完成时朝向。角色提交任务后才移动，不能由请求指定坐标。
- `TaskDialog:481,404` 经 `BattleNpcService:25–35` 在展示、销毁时发送 chat_with_npc_begin 和 chat_with_npc_end，参数只有 `{npc_id, npc_no}`。只认当前场景、已进入本人视野且实例号和模板号均匹配的服务端人物。按 `NpcManager:405` 默认半径与人物三维距离判定，走远、切图或人物消失即结束；未找到独立确认回包。仅对话不结算任务。
- `tasks[15259]` 接取动画为 15242。`imp_tasks:359`、`task_manager:909–937` 按任务播放。`cutscene_manager:159,299,620` 上行起止编号及同一次播放 ID，`clean_up:598` 仅对 `CUTSCENE_GUIDER=15242` 设置 `CUTSCENE_GUIDER_END_POS=(130,-24,181)` 和朝向 2.6。离线服只在场景 74 下发该接取动画后、本人仍在 15257 目标附近时接受一次匹配的结束通知。沿用同场景定位及地形容差。15259 的目标位置另需客户端上报及服务端测距。
- `TaskNavigate:126,172–181` 按场景导航点的 `No=2`、`qinggong_coordinate` 和 `qinggong_choice` 选飞跃。`StateNavigating:1389,1440` 播放 `qfly` 至动作结束信号，`SyncMainPlayer:42,51` 发 `start_local_move(space_id)` 与 `stop_local_move(pos,b=True)`。仅处理场景 74 的任务 50605、50606、50608，分别匹配导航点 22、48、31。前两段落点还须进入触发区 18、19。31 号点目标高度 −15.468，任务 50608 的甲板高度 −17.1，本机安卓定位后实测 −17.1535。只在该处允许结束信号处于两个高度之间，按任务坐标落地，实际到达仍由本人上报。
- `StateNavigating.__fly_anim:1389` 先发起本地移动，再从当前物理位置朝目标播放动画。[沧海离线安卓记录](../runtime/HJYY-Dev/checks/overnight-1222/w5-island-chain.json)中首帧已升高最多 2.304 米。离线服以最后接受的地面位置计算路径和时长，首帧水平位移及距导航点的水平距离均不能超过原导航半径，不能逆向，三维位移照常扣减。中间位置不触发任务、不写存档、不向旁观者广播。保留同一角色、任务、场景、腾空、路径、超时和落点校验。首帧调整待安卓复测。

## 序章离场（独立安卓已验证重登）

- `player_info.py:818` 调用 `worldm.py:2317` 和 `space_common.py:421,752,1543`。当前场景为 19 或 74 时直接显示 `text_msg[162416]`，完成任务本身不能解除这道限制。
- `tasks[15250]` 只有接取动画 15250，无结束动画或交付对话。沿用 `imp_tasks.py:332,359` 的接取动画和本人交付成功回包。按 `post_task` 反查 `pre_task`、`school_no`，从唯一后继的 `fetch_space_no`、`fetch_space_position` 读取落点，朝向沿用 `scene_info.orientation`。华山为 2430 的 11，云梦为 2320 的 19286。后者与 8 共用地图 16，保留任务指定场景号。
- 本服离线策略是仅在自动序章模式下，完成本门派整段序章并成功交付 15250 后离开 74。旧存档重登在 `worldm.py:1050` 的首次加载完成后按已提交进度恢复。使用 `PlayerAvatar:295,300` 的 `on_teleport_out/in`，不接取后继、不补发奖励、不改引导和出生存档。死亡、已有转场或客户端报告缺图时不发起，加载失败沿用单次回退，不循环。[双安卓重登](../runtime/HJYY-Dev/checks/overnight-1222/w4-trades-exit-android.log)已确认华山与云梦自动到达并能打开角色面板。交付当场离开仅做了自动化回归。原服传送时机未确认。
- 两次离线安卓记录均在交付 15250 后才上报动画开始，约 26 秒后上报结束。按 `task_manager.py:909–955`、`cutscene_manager.py:159,299,620` 绑定本人已下发的动画、当前场景和同一个播放 ID。交付和有效的结束通知都到达后才传送，允许客户端主动跳过动画。中断连接后按已提交任务恢复，不用固定延时。
- `Net.update_invalid_world:570` 发的是世界资源批次号，两版 `WorldBatchHandle.get_resource_keys:43,54` 均按 `datam.map[batch_id]` 读取资源。实表服按 `scene_info.map_no` 匹配缺图，华山为 19、云梦为 16。

## 通用主线的切图和续接（server-only draft）

- 沧海 `tasks[15410].post_task` 指向 15411，后者的 `pre_task` 指回 15410。两项都在场景 23，交付人物都是 15229。本服保留 15410 交付后和重登落地时的空任务栏，收到下一次有效地面位置后自动接取 15411。玩家走一步即可触发，原服的接取时机未确认。
- `tasks[15417].finish_space_no` 与 `tasks[15418].parallel_universes` 都是 15111。沿用 `PlayerAvatar:295,300` 的传送消息，按 `scene_info` 只读解析场景。加载提示不能确认到达。本服等待首个通过位置和朝向校验的移动包，再同步已提交的交付与后继任务。加载失败回到原地图后也要确认落地，断线则沿用登录恢复，均不重复发奖。
- 台服 `normal_answer_panel.py:284` 和 `normal_answer_panel_new.py:405` 的 `close_answer` 都计算 `float(self._right) / self._sum`。`task_service.py:1607` 原样转发，故 `finish_task_normal_question` 接受 0 到 1 的比例，含两端。`avatar/tasks.py:87` 默认值为 −1，`task_checker.py:212` 只把负值判为未答。归档里的主线没有同时配置 `ques_bank_no` 和 `ques_num` 的任务，未为此开放其他任务类型。

### 玄沙舵手机飞跃复现
台服 TaskNavigate:172–181 取路线，StateNavigating.__fly_anim:1389 从实际位置起跳。手机 50605 可从刚交付的 tasks[50604].target_position 附近直飞 22 号点目标。50606 在 48 号点水平半径内起飞，首个空中采样距导航点 1.85 米，距已验地面却只有 0.82 米。本服在这两段分别接受有任务依据的起点和已在圈内的起跳位置。保留首帧位移、方向、时间、走廊、终点与触发区检查。未改游戏存档或任务进度。
断线副本实测在两屋顶之间低处重登，点 50606 后客户端发出 start_local_move 和 stop_local_move，再直接上报终点。服务端仍拒绝未飞行的终点。仅在已完成 50605、起点异常、角色低于两屋顶且位于两端之间、报点落在目标触发区时，将纠正位置设回 50605.target_position（也是 48 号起点）。这是本地防卡策略，不是台服传送规则。不会代交任务或改奖励。
同一断线副本再次飞跃时，落地信号在 (87.2274, −8.9587, 82.4740)，相对 19 号触发区中心低 1.259 米。再次寻路踏上斜屋顶时起点水平偏移 1.677 米。50606 只在既有短距预算内沿固定航线允许前移起步，落地按导航容差检查三维距离并核对末帧与结束信号的水平范围。服务端定位到任务表落点后仍按完整触发区高度判定。
