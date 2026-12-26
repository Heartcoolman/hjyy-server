# M0 协议选择

> 本页保留各阶段的技术记录和当时的验证范围。当前启动方式见[首页](../README.md)，随仓库发布的表见[数据说明](../data/README.md)。

依据本机交接文档、ENGINE_LOGIN_ENTITY_SPEC 第 2–4 节、PROTOCOL_SPEC 第 2–4 节和工程内的四份原始定义。后续需验证的假设集中在 [兼容性清单](compatibility.md)。

## 构建

[原始协议](../schemas/original/) 保持字节不变。[清单](../schemas/manifest.json) 记录各文件 SHA-256 及空 bytes 默认值数量。构建时在临时目录为 common、server_common、gate_game 分别补齐 7、8、2 个空字符串默认值，并调整临时 import 路径以便 Python 按 generated 包名导入。服务端启动时核对服务、关键方法下标、消息类型及 proto2 必填字段。未启用国服可选压缩扩展。

## 消息流

标准帧的四字节小端长度包含两字节方法号和消息体。上行 0x8000 中只允许一个长度完全相符的内层帧。内层 9 处理 AreaMessage，内层 7 处理 ForwardPosInfo。下行 12 创建全局实体，11 调用实体方法，4 销毁实体。下行方法携带数字索引和方法名，上行按索引、实体和状态分发。

| 交换 | 传输状态 |
|---|---|
| seed_request、seed_reply、session_key | 明文帧 |
| session_key_ok、connect_server | 双向独立 RC4 流 |
| connect_reply 和随后所有消息 | 发送先 zlib 再 RC4，接收反向处理 |

双方只用本工程测试密钥。测试握手采用 RSA-2048 OAEP，摘要和 MGF1 都用 SHA-1，校验当前随机数、20 字节会话键及两段填充长度。连续压缩流按 Z_SYNC_FLUSH 刷新，模拟客户端上行窗口 12、内存级别 5，服务端发送和双端接收窗口 15。仅为旧协议本地互操作保留这一套参数。

## 容易混淆的字段

- 连接 ID、临时账号实体、持久账号、角色、场景实例各自独立。实体 GUID 为运行期非零整数。两套 ID 表示都共用数据库中的 12 字节原值。连接 ID 独立校验，台服样本采用 16 字符 Base64，兼容先前 12 字节本地测试输入。
- 参数列表使用 oper 44，字典使用 45。混合参数用 __args 保存位置参数。M0 已登记的业务方法只接受规格中声明的位置参数。二进制值保持 bytes，文本只在明确边界解码，时间戳默认 double。
- 建立实体时，AoiProp.props 里的赋值项使用[单独的类型编码](../src/hjyy/protocol/area_props.py)。整数、浮点、字节串、列表、字典依次使用顶层 6 至 10，嵌套 34 至 38。安卓端确认了 Account.hostnum 和主角嵌套属性的读取。其他组合由独立测试解码器检查。运行中的增量修改语义尚未验证。
- 账号创建时在 props 中发送配置的 hostnum。安卓端进入创角确认页会在主角出现之前读取它。开发包的本地身份要求服务器号正确、sdkuid 在白名单内且与 dev_local 渠道的 uid 一致。此路径只用于自建测试身份。
- 登录后可以按账号和服务器读取、保存或清除昵称与捏脸草稿。保存成功响应为 0 和规范化后的昵称。创角另行验证门派、体型、昵称和外观，保存后刷新角色列表，等待客户端自己发起 player_login。
- space_sync_not_download 在选角期由 Account 上报，在进场后由 PlayerAvatar 上报。两者均只接受一个整数列表。只记缺图数量和当前地图是否在列表内。
- 账号 become_player 传四个参数，末项为 [-28800]。rpc_hotfix 传一个空列表。主角 become_player 没有参数。角色列表以 avatars、history、online_pids 发送，player_data 由客户端事件层构造。
- 默认握手期限为 10 秒，单次等待消息及分发期限为 180 秒。单帧长度上限 4 MiB，明文发送队列上限 16 MiB 和 256 帧，属性嵌套上限 32 层。
