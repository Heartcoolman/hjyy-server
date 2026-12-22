# M1e 本机文字聊天

[聊天服务](../src/hjyy/services/chat.py)根据当前在线角色决定收件人，给每人生成一份独立字典。本文记录 Python 业务层和在线名册的验证结果。安卓端的实际连接、头像显示、私聊输入框和发送失败提示仍待实测。

## 三个频道

| 频道 | 收件人 | 本机测试结果 |
|---|---|---|
| 世界 `world` | 当前服内正常游戏且未屏蔽发言人的角色 | 同图近处、远处、另一张图和本人各一条 |
| 附近 `space` | 同一场景实例、三维距离不超过 40 的角色，含本人 | 距离 39、40 收到，41 停止。另一实例即使坐标相同也收不到 |
| 私聊 `personal` | 发件人与指定的在线角色 | 双向各试一次，第三人无法取得消息或两人的历史 |

研究目录的 `M1_WORLD_AOI_SPEC.md` 第 6 节确认了字符串频道、文本长度配置和普通场景的 40 单位显示范围。本地服务端按相同半径筛选，并选用三维直线距离。角色模型的显示范围另由场景表控制。附近消息的 `axis` 取发送时服务端保存的位置。发言人缺坐标时拒发，其他缺坐标的角色不接收附近消息。

## 对接方式

1. 每个世界持有一个 `Chat()`。角色进入游戏时用 `chat.remember(char.id)` 登记内部角色号。也可以在启动时用可信的本地角色清单登记。当前进程未登记且不在线的角色会返回 `unknown_target`。
2. `roster(world)` 返回以 12 字节角色号为键的在线快照。切图等待落地时暂停收发。落地后从角色当前所在场景取位置，保留的家乡存档坐标不参与判断。
3. 通过 `chat.submit(peers, session.session_id, data, codec, request_id=key)` 接收单个请求字典。频道取 `c` 或 `channel`，同时出现必须一致。仅取正文 `msg` 和私聊目标 `to_pid`。若显式提供 `msg_type`，只接受普通消息类型 1071。数字频道、私聊缺目标、公共频道夹带目标均拒绝。
4. `result.status == 'ok'` 时只遍历一次 `result.recipients`，其中已包含发件人。逐一调用 `chat.payload(roster(world), result, recipient, codec)`。连接标识、角色、实体或场景代次改变时返回 `None`，附近消息还会重新检查距离。只向与快照匹配的当前连接发出非空字典。失败时收件人为空，只向发件人反馈状态。
5. `codec.parse` 和 `codec.wire` 分别处理输入和输出的角色号。消息的 `entity_id`、`user_id`、昵称、等级、门派和体型来自发言人档案。私聊的 `to_pid`、`to_name` 来自目标角色的档案。客户端提交的身份、坐标、系统标识及附加字段均不转发。以 `@` 开头的文字同样只作正文，不执行开发命令。日志不要写入请求、响应或历史正文。

## 本机消息入口

[聊天入口](../src/hjyy/services/chat_gateway.py)只在世界已启用、发言人属于当前连接时受理。进入 `handle(session, name, args)` 前不要持有角色锁。确认发言后先释放发言人的锁，再给每个收件人单独加锁并复查当前名册。多人投递并行进行。单个收件人断线或等待超过 2 秒时只增加 `chat_delivery_failed` 计数，其他人继续接收。超时的写入可能已经排队，服务端不自动重发。

| 请求 | 本机处理 |
|---|---|
| `chat_send_message(data)` | 每个有效收件人各获一次 `chat_rpc_receive_chat_message(message)`，发言人不再单独收到成功回执 |
| `chat_get_personal_chat_history(to_pid, page)` | Python 模拟端收到 `chat_do_event`。事件 1 的 `data` 来自 `history_payload` |
| `chat_dec_personal_unread_num(pid, num)` | Python 模拟端收到 `client_sync`，附状态 `ok`、目标角色号 `to_pid` 和剩余未读数 `unread` |

模拟端的拒发结果也通过 `client_sync` 只反馈给本人，字典仅含 `status`。这里的事件号 900003 是本地约定。其他连接不处理历史和已读请求，也不下发这种回执。实时消息使用本地展开字典，安卓端实际采用哪条连接、是否已有本地预显示仍需验证。

## 拒发与重试

发言必须是非空、可打印的单行文本，按 UTF-8 解码后最多 99 个 Unicode 码点。超限返回 `too_long`。无效编码、空白或控制字符返回 `invalid_text`。可用 `Chat(interval=秒数)` 设置每个角色各频道的最短发言间隔，默认关闭。尚未套用等级、收费和特殊场景规则。

服务器用 `chat.mute(pid)` 禁言，发言返回 `muted`。角色用 `chat.block(peers, session_id, target)` 屏蔽他人，两者传 `enabled=False` 可解除。屏蔽者不再收到对方的公共消息，双方私聊均返回 `blocked`。私聊给自己或编号错误返回 `invalid_target`，已知但不在线返回 `offline`。以上情况均无成功回显或新历史。

每个角色保留最近 128 个成功请求的 `request_id`。只有 Python 模拟端可以在请求字典里传这个字段，允许 0 到 2⁶³−1 的整数或 1 到 64 字节的非空白、可打印 UTF-8 文本。同一请求再次提交返回 `duplicate`，进程内重登后仍生效。没有稳定请求标识时省略这个字段，相同文字可以再次发送。客户端显示用的 `ID` 不能用来判断重试。

## 私聊历史与未读

会话按双方永久角色号排列。成功受理时记录一份私聊，默认每对角色最多 50 条，可调 `history_limit`。未读数只统计仍保留的对方来信。记录代表服务端已接受，无法证明界面已经显示。断线重登保留记录，重启进程即清空。没有离线投递、跨服或数据库写入。

- `chat.history(peers, session_id, target, page=0, page_size=20)` 从最近一页开始，页内按发送顺序排列。调用者只能查询自己参与的会话。
- `chat.history_payload(peers, session_id, target, codec)` 返回含 `to_pid`、`page` 和 `c` 的字典。这里的 `c` 是展开的消息列表，供 Python 模拟端使用。安卓历史消息还需核对打包格式。
- `chat.unread(peers, session_id, target)` 只读计数。`chat.read(peers, session_id, target, num)` 从最早未读开始标记，返回剩余条数。省略数量会全部标为已读。

## 复验

从服务端根目录运行以下命令。集成测试使用临时目录和本机回环地址。

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -B -W error::ResourceWarning \
  -m unittest -v tests.unit.test_chat tests.unit.test_chat_gateway tests.integration.test_chat tests.e2e.test_chat_flow
```

这组测试共 [29 项](../runtime/HJYY-Dev/checks/m1e-chat/chat-flow.log)，均已通过。本机终端可输入 `@as 3 @block 5 1` 让角色 3 屏蔽角色 5，`@as 3 @mute 1` 暂停角色 3 发言。末位改成 0 可解除。编号必须取自当前 `@status`。普通聊天框中的文字始终作为消息处理。

- [13 项业务测试](../tests/unit/test_chat.py)使用四名虚构角色核对投递范围、身份、屏蔽、去重和历史。
- [9 项入口测试](../tests/unit/test_chat_gateway.py)用内存中的模拟连接检查同时互发、拒发、切图等待、断线、超时和专用回执的接收范围。
- [1 项名册集成测试](../tests/integration/test_chat.py)用两个本机 Python 客户端完成登录、从场景 74 切到 2104 和重登。聊天部分直接调用业务层，确认旧场景或旧连接的消息不会借新连接发出。
- [6 项端到端测试](../tests/e2e/test_chat_flow.py)从登录开始，经实际本机连接验证三个频道、距离边界和切图、历史和未读、屏蔽和禁言、断线重发与双向并发，也检查所有本机日志都没有写入指定测试正文。
