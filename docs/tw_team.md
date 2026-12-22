# M3b.01 台服 63.1.1.79 普通组队

两台独立安卓已验证「创建队伍 → 空位 → 推荐队友 → 邀请」、拒绝和接受、成员移动、请离、队长移交、断线重登与最后一人退出。便捷组队可以显示队伍、提交申请，但离线时队长无法通过申请列表审批。请从推荐队友发起邀请。

- `rpc_catalog_full`、`avatar_members/imp_team:15,19` 和 `TeamService.on_server_event:58` 声明下行 `team_event(event,err,data)`、`team_member_update_position(position)`。先发属性，再发事件。成功码 1，同名通知按 `common/consts/team:246` 加 2000，离线用 `TeamMain.do_event:1153` 处理的 logout=3。
- `other_avatar/team:13–40` 仅公开 team_id、leader_id、capacity、cs_team_tag、cs_team_members。`avatar/team:41–85,103–123,133–196,252–273,351–373,412–418,476` 定义本人 base、players_base、members、is_ready、task_data、apply_data 等。成员槽每组 5 位，空位为空串。键和值均用角色线上 ID。队伍字段没有 PERSISTENT。
- `MemberInfoItem.dict_from_player_base:41` 取 attr.XIUWEI，`TeamProp.update_member_info:450` 写入 players_base。仅当前成员本人可看队内修为。申请、邀请、推荐、队伍列表及详情均不传修为和场景实例号。
- `TeamHandler:63,520` 读 team.is_ready 后发送 team_create(capacity)，默认 5。`TeamHandler:347–423` 校验容量 5、10、15、20，换位使用从零起的槽号，整队排列须保持原成员。`TeamMain:922,990` 读成员昵称、等级、门派、体型、在线状态和服务器。队伍编号由本机服生成。
- `WorldTeamPanel:405`、`team_main:336,1296`、`float_menu:341` 可从队伍页创建，点空位加号选「推薦隊友」。`TeamInviteHandler:35–45,69–87,114–201` 发 team_find_recommend_players(target,min_lv,max_lv)、team_invite(pid,hostnum)、team_deal_invite(pid,opt,{})。`InviteList:213–247` 读 players，邀请回执读 to_pid。`TeamConfirm:145,1239,1807,2737` 读 invite.pid、nickname、target，0 同意，1 拒绝。
- `TeamHandler:100–122,204–249,261–294,425–489,530–620,636–822,945` 定义 team_apply(tid,target,{})、team_apply_teams(tids,cs_team_datas,target)、team_deal_apply(pid,opt)、team_clear_applys、team_change_leader(pid)、team_kick(pid)、team_leave()。申请按本人 team.apply_data.ids 和角色键读取。`team_handler.py:235,568`、`team_apply_list_base.py:329` 经 `MiscService:132,162` 请求外部资料。客户端默认开启 HTTP_REDIS，离线服务不访问该接口。
- `TeamList:899,1013,1629,2085` 本地 team_find_teams(target) 读 team_list，各项含 tid、base.target、members.{capacity,leader,members,size}。`TeamDetailTips:153,216,260` 的 rpc_fetch_team_detail(tid,{}) 同样读取这些字段。跨服请求不在本轮范围。
- `team_data[1]` 的 join_team_level、invite_time、apply_time、find_teams_limit 和 `TeamInviteHandler:13` 的 3 项接收队列校验等级、期限和列表。`common/consts/team` 定义 TARGET_ALL=0、事件码和错误码。`TeamHandler:296–345,834–869` 与 `TeamState:666` 按 team_task 约束目标、人数及等级，带 team_target_require 同帮派要求的目标不作无条件放行。
- `TeamHandler.get_lev_range:834` 按 team_task.link_gameplay 关联 play_index.require_level。`LeaderState._try_change_target:447` 切换容量后清除不符合 need_team_type 的目标。只同步手动目标和自动匹配开关，不自动接纳申请。
- `SimpleAreaMap:521–540,855` 发送 team_pull_member_position，按同场景角色编号读取三维坐标。`TeamService:192` 同时比对 space_no 和 space_id。本机服仅给拉取过的同队会话推送已接受的同场景位置变化。
- `world_map.py:1013–1037` 查当前区域打开普通地图，`area_map.py:2145–2155` 直接读取视野内队员位置。查其他区域进入简图，才会出现上述位置请求。
- `gui/handler/team_handler.py:73–85` 的邀请结果直接读取 nickname 和 opt，拒绝才显示文字。非队员不能依赖 `TeamService:60–64` 补名。按 `common/consts/team.py:139–140` 选项为字符串 0 或 1。请离时本人通知读 leader_nickname。
- 本机策略为每个世界按角色保留队伍至成员离开，掉线只标离线，重登重发当前投影。队长主动离队后优先选最前的在线成员，末位离队即解散。没有独立解散调用或跨重启持久化证据。不接入跨服、外部资料服务或副本匹配。
