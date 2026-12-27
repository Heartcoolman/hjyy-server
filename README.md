# hjyy-server · M0 本机原型与 M1 场景实验服

[NAS 进度看板](http://192.0.2.5:18742/) · [完整计划](http://192.0.2.5:18742/#plan) · [项目记忆](PROJECT_MEMORY.md) · [记录与发布方法](progress/README.md)

服务端只监听 Mac 的 IPv4 回环地址。Python 测试客户端验证协议、异常处理和存档，不加载图形资源。另有一套隔离的 HJYY-Dev 安卓模拟器，使用本地开发包和已经备份的台服资源。

安卓模拟器已离线完成登录、华山和云梦创角、双角色切换、进入玄沙舵、移动、保存和重登。M1 另有独立的实验库。进场可见一个人形 NPC，远离后消失，返回后重新出现。等级和生命值能在游戏中更新，重启后可恢复。

[跨图与失败恢复](docs/m1d_visit.md) · [同图定位与越界纠正](docs/m1d_position.md) · [双人实测与启动步骤](docs/m1c_pair.md) · [单人场景与首个 NPC](docs/m1_framework.md) · [M0 安卓实测](docs/emulator_offline.md) · [测试报告](docs/test_report.md)

两台离线安卓模拟器已验证双人同屏、双向移动、转向、停步、武器显隐、视野进出和退出重登。用 `python3 -B scripts/serve_lab.py --pair` 启动双人实验服，去掉 `--pair` 启动单人实验服。两种模式与 M0 共用端口，请一次只运行一个。尚未验证实体手机、任务、战斗或 NPC 对话。

运行 `python3 -B scripts/serve_lab.py --travel` 可在独立测试库里验证坐标定位、范围检查、移动速度和跨图。当前覆盖玄沙舵与地图 2104 的两个测试区域。此模式使用双人模拟器副本，首次启动会读取双人实验库。使用 `@status` 查角色编号，在本地终端输入 `@as 3 @map 2104` 前往或 `@as 3 @map home` 返回。请将 3 换成实际编号。

## 本机服务端回归测试

在本机已验证的 Python 3.14.3 环境中运行。依赖为 protobuf 7.34.1 和 cryptography 48.0.0，已生成的四份消息模块随工程保存。下例跳过依赖原始归档或 R6 存档的检查，仅读取已导出的台服数据。

~~~sh
cd ./hjyy-server
HJYY_TEST_NO_ARCHIVE=1 HJYY_R6_TEST_SAMPLE=/dev/null python3 -B scripts/run_e2e.py --all -j 6
~~~

去掉 `--all` 只跑端到端测试和模拟器自检。默认排除四个长实战模块，使用 `--all --slow` 可纳入这些模块。直接指定文件、模块或用例也会运行选中的长实战。并发时默认按模块分组，模块数少于进程数时按用例分组。可用 `--granularity module` 或 `--granularity case` 固定分组方式。

脚本使用临时目录、本机回环端口、内存测试密钥和独立 SQLite 数据库。只有获准读取原始归档时才去掉 `HJYY_TEST_NO_ARCHIVE=1`。如需核对已停服的 R6 独立样本，将 `HJYY_R6_TEST_SAMPLE` 指向获准使用的副本。省略该变量会查找原有本机存档。

## 离线查看属性变化

运行 `python3 -B scripts/demo_sync.py` 可以直接比较本人、旁观者和临时存档的结果。演示不启动服务端，也不打开已有角色存档。各组用例和结果见[本机测试报告](docs/test_report.md)。

[台服资料核对与剩余验证](docs/tw_offline_verification.md) · [属性同步设计与验收](docs/property_sync.md)

## 手动运行 Python 服务端和测试客户端

以下命令使用日常数据库。安卓模拟器使用另一个数据库和同一个端口，请按[隔离实验服说明](docs/emulator_offline.md)单独启动。

第一个终端启动服务端，按 Ctrl+C 保存并退出。

~~~sh
cd ./hjyy-server
PYTHONPATH=src python3 -B -m hjyy
~~~

第二个终端运行模拟客户端。

~~~sh
cd ./hjyy-server
PYTHONPATH=src python3 -B -m tests.simulator
~~~

首次登录空数据库时会给 test_user_001 创建“少侠001”，再次运行会选择已有角色。独立进程验证已在本机留下该测试角色。要从另一个测试账号开始，在客户端命令末尾追加 `--uid test_user_002`。正常输出会报告场景、坐标、心跳和对时。

设置见 [config/local.toml](config/local.toml)。手动运行默认端口为 19001。修改端口或切换到 Base64 后，客户端也要带上对应的 `--port` 和 `--id-format base64`。配置只接受 127.0.0.1，测试身份仅用于本地流程演示。不要提供真实账号、口令或第三方密钥。

## 文件与排查

- 数据在 `runtime/data/hjyy.sqlite3`，正常关服、断开及定期保存都会写入坐标。使用同一份存档时应保持场景编号一致。
- 首次手动启动自动在 `runtime/keys/` 创建测试密钥对。也可以事先运行 `python3 -B scripts/generate_test_keys.py`。模拟客户端仅读取公钥。不要共享运行目录。
- 先看 `runtime/logs/sessions.jsonl` 中最后一个状态，再用同一个 session_id 查找 protocol.jsonl 和 errors.log。未处理调用记录在 unknown_rpc.jsonl，按类型和数量概述参数。server.log 保存启停和计数。
- 协议只需在重建时用到本机 protoc 34.1。执行 `python3 -B scripts/build_protos.py` 后重跑完整验证。工程构建和运行均不依赖相邻研究目录。

[架构与数据](docs/architecture.md) · [协议选择](docs/protocol_decisions.md) · [兼容性待验项](docs/compatibility.md) · [测试报告](docs/test_report.md)
