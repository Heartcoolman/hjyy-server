# 创角后切换角色 · 台服 63.1.1.79

状态为 `server-only draft`。本机归档中的 `net/entities/account.py:59` 将 `show_player` 交给
`net/net.py:395`，登录状态下分发 `E_NET_LOGIN_SELECT_CHAR`。
`controller_new/controller_parts/face_argument/face_score.py:127` 在普通创角后选列表末项，
`service/login/login_service.py:715` 经 `net/net.py:264` 调用 `net/states/login.py:106`，
由 Account 发 `player_login(player_id)`（144050359）。`face2/face_login.py:96` 同事件分支直接返回。
`net/states/login.py:52` 收到 PlayerAvatar 创建才切到游戏。此前 Account 的心跳定时器仍可运行
（`net/entities/account.py:245`），`net/net.py:570` 上报资源时也按当时可用的实体选择目标。

旧日志只证明发出快照后发生方向或目标错误，不能确定具体方法。切换期间拒绝时仅额外记方法编号、
方向或目标错误类别及本连接上个临时 Account 是否匹配，沿用会话阶段。首个角色请求或移动结束该窗口。
不记录实体编号、账号、方法名或参数。旧目标不得进入角色或账号处理器，未证实的消息仍拒绝。
