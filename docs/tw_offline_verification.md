# 台服 63.1.1.79 离线核对记录

本页保存安卓实测之前的资料核对结果和 84 项测试基线。随后在安卓模拟器上完成了游戏本体的登录、创角、选角、3D 场景加载、移动和重登。最新记录见[模拟器实测](emulator_offline.md)。物理手机未参与。

## 备份核对

归档目录为 runtime/backups/com.hjyy.clx-20261221-2345。下列命令只读。源码和测试不依赖研究目录，单独复核资料时需要相邻的 hjyy-server-research 及现有备份。

~~~sh
cd ./hjyy-server
backup=runtime/backups/com.hjyy.clx-20261221-2345
(cd "$backup" && shasum -a 256 -c SHA256SUMS)
python3 -B scripts/verify_tw_sources.py "$backup"
~~~

清单中 11 项 SHA-256 校验全部通过。[核对脚本](../scripts/verify_tw_sources.py) 从研究脚本的语法树读取核心模块名单，在内存中读取归档目录和文件内容，不调用 ADB，不执行客户端模块，不解包到磁盘。核对时采用 M2 §1.1 所列的两个清单分组及键名格式，按相对键去重。补丁索引 SHA-256 为 8197a117de40ea429bc5a9ff843960d837a5b0d735cb97f076dc81deceb227d0。

| 检查 | 结果 | 依据 |
|---|---:|---|
| 核心模块 | 34 / 34 | 归档与 decoded/raw 的文件逐字节相同，且对应 dis 文本存在 |
| M2 附录 B | 67 / 67 | 资源键、大小和清单内的摘要匹配 |
| 补丁清单中两位目录加 32 位文件名的资源键 | 62,405 / 62,405 | 62,336 个 Patch 清单匹配，65 个 Package 清单匹配，4 个 APK 覆盖项 |

上述集合有重叠，不能相加。原包覆盖项为 net_config、serverlist_manager、sdk_manager、login_sdk_sa，均与 APK 内对应文件直接比对。多版本清单允许匹配其中一份已登记的大小和文件摘要。本检查不证明所有键都是 Python 模块，也不证明引擎已经加载了某一版本。归档另有 115 个 Worlds 下的 iworld.bin 文件。未据此推断出生地图一定可进入。

## 静态证据和代码变化

表中的数字为研究目录 decoded/dis 下的文本行号。客户端代码未执行。

| 问题 | 台服证据 | 本机处理 |
|---|---|---|
| 新连接 ID | engine__common__IdManager.dis.txt 第 91–146 行，engine__client__AsioGateClient.dis.txt 第 531–538、1057–1061 行 | 默认生成逻辑将 12 字节 ObjectId 编为 16 个 Base64 字符，传给连接接口。模拟客户端使用该形式，网关另接受旧版 12 字节测试输入。原生层最终字节仍待实测 |
| 角色和场景 ID | IdManager 第 105–119 行的转换函数直接返回输入，engine__common__RpcMethodArgs.dis.txt 第 919–932 行对非空 EntityID 透传 | 连接 ID 与实体编码解耦。暂保留 raw 和 base64 两种实体配置，数据库始终为 12 字节 |
| 握手 | AsioGateClient 第 788–796、1057–1109 行 | 核对先发送再切换的顺序。存在条件性压缩分支，不据此启用额外格式 |
| 账号 | hexm__client__net__entities__account.dis.txt 第 429、513、614、1122、1182 行 | 四参数激活，版本应答为单个空列表，账号心跳有回调 |
| 选角 | hexm__client__net__net.dis.txt 第 1902–1930 行和 [M1 §2.1](../../hjyy-server-research/M1_WORLD_AOI_SPEC.md) | 下行字典为 avatars、history、online_pids。条目补齐顶层 face_info_version、预览 hair 和 face。台服用单参 player_login，已有双参兼容分支仅留给旧测试 |
| 主角 | engine__client__ClientEntity.dis.txt 第 967、999 行，hexm__client__net__entities__player_avatar.dis.txt 第 529–635、1065、1453、1564–1580 行 | 主角激活零参数，保留 base.nickname。场景坐标与创建快照一致。900001 仍仅是模拟对时事件，不能当台服事件号 |
| 进图 | hexm__client__net__entities__space.dis.txt 第 119、152 行及 engine__client__ClientSpace.dis.txt 第 215 行起 | 只有模拟器完成加载。服务端 IN_GAME 代表消息发出，没有假设额外的客户端 ready 包 |

[门派映射](../data/tw_school_models.json) 按 M1 §2.1 逐行录入，保留源列次序，用独立按体型排列的预期值检查所有 10 个门派的 40 个组合。22 个可用，18 个被拒绝。模型只用于本地校验。缺体型时取该门派第一项是原型默认策略，旧记录不自动改写。缺版本时仅在对外字段使用 0。捏脸数据没有经过真实骨骼、模型与版本联动校验。

## 安卓实测前的本地验证记录

- 改动前的 52 项测试通过。新增 7 项选角和 ID 测试，另加 25 项属性同步测试，合计 84 项。详情见[同步设计与验收](property_sync.md)。
- 现有数据库只读入内存，查询测试角色的门派体型组合对应模型 1500。两种 ID 配置下选角记录都能映射回同一角色，列表与主角快照的捏脸版本及外观一致。现有数据库前后 SHA-256 均为 81a522a803ac1c2294d7b673075eddd16228bbe6544f0ae4138fb1f61ac1ed7e。
- 地图 74 及坐标 (416.635, 58.157, 324.037) 来自 M1 §5.1 的近景候选，未改动默认地图 1。仍需检查真实模板入口、资源完整性、落地与相机，随后观察首次进入、重登及移动。
- 本次没有改动客户端、研究目录、备份或持久角色存档。测试服只在回环地址和临时端口运行。真实场景验收要另行记录本人模型、加载事件、输入响应和重登结果。
