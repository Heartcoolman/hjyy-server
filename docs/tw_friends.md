# 台服好友和私聊

依据为本机 63.1.1.79 的 rpc_catalog_full、台服脚本和 HD/bin_table/index125#40 的 friends[1]。

- imp_friend.py:15 和 friend_service.py:860 将 friend_do_event 的 event、errcode、data 分发给好友界面。成功码为 1。
- friend_popup_recommend.py:70、236、248、429、470 使用推荐事件 17 和搜索事件 32，读取 _id、server_hostnum、base。性别 2 表示不限，1 男 0 女。头像查询等待半秒后可显示原资料。
- friend_service.py:167–203 由 friend_send_friend_request(pid,hostnum) 发送申请。事件 3 更新申请按钮，28 提醒收件人。
- team_confirm.py:243–249、1357–1362、1894–1901 直接从事件 28 的 data.nickname 渲染快捷提示，从同层 pid 同意或拒绝。申请列表另读 friends.friend_requests。
- avatar/friends.py:12 和 friend_popup_apply.py:147–200、260 用 friends.friend_requests 列表显示申请。每项依次为角色 ID、昵称、等级、门派、体型、服务器号。申请页也有半秒定时刷新。
- friend_add_friend(pid) 同意，双方收 4 和 5。friend_remove_friend_request(pid) 拒绝。申请列表更新后用 26 刷新。
- friend_remove_friend(pid) 对双方发 6 和 7。好友初始化 12 按角色 ID 索引，资料包含 id、hostnum、online、base、chat。8 和 9 通知上线和离线。
- friend_add_blacklist、friend_remove_blacklist 对本人发 10 和 11。聊天和申请需要检查双方屏蔽。common_pop_player_info.py:2476 和 text_msg[216119] 明确加入黑名单会解除好友关系。
- friend_list_all.py:349、358 和 friend_chat_handler.py:146、307 可从全部好友的姓名行打开个人聊天。chat_service.py:1392、1437 请求私聊分页和扣减未读。
- `config/client.py:172` 开启 HTTP_REDIS。`friend_service.py:516–558` 取最近联系人时会请求外部资料，单有 friends.chat_history 时离线列表仍可能空白。645–650 行按事件 27 的 id 去重、补入公开资料，再通知 `friend_list_recent.py:76–98,262–282`。离线服在登录和私聊投递后仅向本人补该事件，屏蔽者的列表排除已屏蔽角色。
- friend_chat_handler.py:307、386、417、542 传目标 to_hostnum，按 to_pid 和 entity_id 筛选当前私聊，收到本人的回显时清空输入。chat_service.py:1734 末尾对非零错误显示本地提示。
- friends[1] 给出主动申请等级、好友和申请上限、重复申请间隔、黑名单上限及陌生人私聊等级。common/misc.py:3082 按 BODY_TYPE_GENDER 查性别。
- friend_recommend_consts.py 给出最近登录窗口 604800 秒、推荐上限 20 和性别枚举。离线推荐优先已在线角色，其次按本服上次登录顺序，不生成推荐标签。

离线边界

- 本地仅使用本服现存角色的公开资料。没有已分配的数字编号时按昵称查询，不将存储行号当角色编号。
- 客户端未给出申请箱满时的精确回包。本地把 request_limit 用作收件箱上限，满时保留旧申请并返回 friend_consts.ERR_TOO_FREQUENCY_OPTS。搜索按同服昵称或角色 ID 精确匹配。
- friend_service.py:1642、1662、1687 的好友备注读写依赖外部 HTTP。离线服务不连接该接口。客户端头像、资料卡也可能等外部资料返回，可用全部好友姓名行和申请计数核对。
