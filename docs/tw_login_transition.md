# 创角后切换角色 · 台服 63.1.1.79

状态为 `server-only draft`。本机归档中的 `net/entities/account.py:59` 将 `show_player` 交给
`net/net.py:395`，登录状态下分发 `E_NET_LOGIN_SELECT_CHAR`。
`controller_new/controller_parts/face_argument/face_score.py:127` 在普通创角后选列表末项，
`service/login/login_service.py:715` 经 `net/net.py:264` 调用 `net/states/login.py:106`，
由 Account 发 `player_login(player_id)`（144050359）。`face2/face_login.py:96` 同事件分支直接返回。
`net/states/login.py:52` 收到 PlayerAvatar 创建才切到游戏。此前 Account 的心跳定时器仍可运行
（`net/entities/account.py:245`），`net/net.py:570` 上报资源时也按当时可用的实体选择目标。

`account.py:25,245–247` 的定时器从 `become_player` 开始，每 60 秒在原实体仍存活、还没创建
Avatar 时发无参 `account_heart_bit()`（450422438）。沧海实测首次版本检查后 60.035 秒选角、
60.048 秒断线。旧日志未记被拒方法，心跳与时序吻合，仍待复测确认。

只在切换后收到的第一帧检查旧账号心跳。客户端方向、原连接临时实体 id、提供的 guid 和方法名
须相符，参数须为空。命中记 `discard_previous_account_heartbeat` 后直接丢弃，不进入账号或
角色处理器，不更新心跳，不发回调。其余方向或目标错误仍拒绝。移动和无效帧均结束匹配窗口。
诊断仅附方法编号和本连接旧目标是否匹配，沿用会话阶段。不记录实体编号、账号、方法名或参数。
