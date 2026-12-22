# M1 场景实验服与第一个 NPC

这里记录单人首次实测。后续的[双安卓实测](m1c_pair.md)使用独立副本，已验证玩家互见、武器显隐、移动和重登。

2026 年 12 月 22 日，在这台 Mac 的离线 HJYY-Dev 模拟器上，用台服开发客户端进了玄沙舵。角色身旁能看到一位红衣 NPC。用摇杆走远，她会消失，返回时只出现一次。把等级从 1 改成 2，生命值从 100 改成 42，界面在游戏中更新。重启服务端和游戏后仍是 2 级、42 点血。测试结束已恢复为 1 级满血。

[初次进场](../runtime/HJYY-Dev/checks/m1-framework/shots/30-start.png) · [同一视角修改等级与血量](../runtime/HJYY-Dev/checks/m1-framework/shots/31-live-level-hp.png) · [走远](../runtime/HJYY-Dev/checks/m1-framework/shots/32-far.png) · [走回](../runtime/HJYY-Dev/checks/m1-framework/shots/33-back.png)

![走回玄沙舵的测试点，右前方只有一位红衣 NPC，左上角为 2 级、42 点血](../runtime/HJYY-Dev/checks/m1-framework/shots/33-back.png)

## 这次验证了什么

[第一次会话](../runtime/HJYY-Dev/checks/m1-framework/report-clean1.json)记录了至少 32 次移动，没有拒绝移动，没有服务端错误。相同位置连续两次要求生成同一个 NPC，再重新加载配置，场景中仍只有一个。下面的距离只使用地图的水平坐标，取服务端发送时的采样值。

| 操作 | 水平距离 | 实体编号 | 观察结果 |
|---|---:|---:|---|
| 登录进场 | 2.764 | 1 | 出现一位 |
| 摇杆走远 | 11.685 | 1 | 离开视野 |
| 摇杆走回 | 7.955 | 1 | 重新出现一位 |
| 手动移除 | 4.198 | 1 | [原地消失](../runtime/HJYY-Dev/checks/m1-framework/shots/34-removed.png) |
| 原地连续生成两次 | 4.198 | 4 | [只出现一位](../runtime/HJYY-Dev/checks/m1-framework/shots/35-spawned.png) |

离开视野时服务器仍保留同一个对象。显式移除后重建则分配新编号。编号只在本次服务端运行期间有效。两次正式复测都用原来的模拟器开发脚本。此前的短时诊断只在模拟器开发副本上运行，用于核对场景内对象数、属性和接口名。

[第二次会话](../runtime/HJYY-Dev/checks/m1-framework/report-clean2.json)在重启后自动创建一名 NPC。[重登画面](../runtime/HJYY-Dev/checks/m1-framework/shots/36-relogin.png)和[恢复后的画面](../runtime/HJYY-Dev/checks/m1-framework/shots/37-restored.png)可以对比。客户端每次进场仍上报 12 次脚本异常，与空场景时数量相同，未出现致命错误。任务、经脉等尚未补齐。点击这位 NPC 没有打开对话。此轮没有实现对话、任务、战斗、寻路或安卓多人同屏。

## 如何复测

三个终端都在 `./hjyy-server` 下操作。只使用既有的 HJYY-Dev、离线资源和开发测试身份。服务端只监听 127.0.0.1，端口 19001。M0 和 M1 不能同时监听此端口。

第一个终端运行带窗口的模拟器。

~~~sh
bash scripts/emulator_offline.sh boot-window
~~~

第二个终端启动 M1 实验服。首次启动将旧模拟器库的内容复制到新库。后续启动直接打开新库。

~~~sh
python3 -B scripts/serve_lab.py
~~~

第三个终端等安卓桌面出现，再检查网络、准备本机端口映射并启动游戏。脚本会核对模拟器标识、飞行模式、默认网络、路由、监听进程、资源版本与开发配置。检查失败时先查原因，保持离线。

~~~sh
bash scripts/emulator_offline.sh check
bash scripts/emulator_offline.sh bridge
bash scripts/emulator_offline.sh play
~~~

取消离线公告重试，选择本地开发服，用实验身份 `test_user_001` 进入华山角色。若角色停在别处，在第二个终端输入 `@tp home`。走到视野外，再回来。可按需输入以下命令，观察每次变化后再执行下一条。

~~~text
@status
@dump
@lv 2
@hp 42
@despawn 3
@spawn 3
@spawn 3
@hp 100
@lv 1
@gaps
~~~

`@status` 列出本次运行的实体编号、位置和可见列表。`@dump` 只给出等级、血量、武器显示、物品堆数和版本。多角色在线时，用 `@as <角色当前编号> @hp 100` 指定目标。`@spawn 3 front` 只在放置点为空时才临时生成到角色前方。命令仅由本地终端接收。没有开放聊天框管理权限或远程管理端口。

关闭游戏后在第二个终端输入 `@quit`。用下面命令查看最后一次连接。也可以用 `--session` 选择完整的会话编号。

~~~sh
python3 -B scripts/emulator_report.py --m1
~~~

## 从表到画面

[world.json](../data/world.json) 保存构建版本、场景入口、进入半径 8、退出半径 11、模板、放置点和测试物品。[门派模型表](../data/tw_school_models.json)确认选角预览的体型组合。[Tables](../src/hjyy/services/tables.py)按表名和正整数主键建立只读索引。已声明的表会检查字段、重复编号和引用关系。扩展表的业务字段需要另加校验规则。

- 图 74 的原放置点 1 使用模板 315038。开发副本确认创建和移除，但画面不够清晰，保留为手动样本。
- 放置点 2 是借用模板 324023 的[酒坛对照样本](../runtime/HJYY-Dev/checks/m1-framework/shots/18-template-b.png)，默认关闭。
- 默认打开的放置点 3 使用本地图 74 的模板 15147。该模板出现在客户端表的第 63 号放置记录中。实验服使用独立序号 90003 和测试坐标 (416.71, 58.43, 326.80)，没有声称这是原剧情中的摆放。模型、头顶名称和称号均由客户端已有资源显示。

[World](../src/hjyy/services/runtime.py) 管理单张地图中的角色和 NPC。每个观察者有独立的[可见列表](../src/hjyy/services/visibility.py)。每 100 毫秒比较一次距离，进出半径之间维持原状态。初见时发可见列表和完整快照，停留时只发变化，远离后停止推送。重入建立新快照。一次写入失败只关闭这个观察者的连接。

[训练模块](../src/hjyy/gameplay/training.py)直接修改普通字典。[属性引擎](property_sync.md)在事务提交时比较修改前后的值，按本人、旁观者、存档分别过滤。选角等级、持久属性和操作结果在一次事务中写入 SQLite。提交失败不发布变化。已验证的生命值与等级使用单字段更新，其他整组替换行为仍需按字段在安卓验证。物品编号 1 仅供 Python 测试，安卓实验服禁用了测试发物品命令。两名玩家之间的位置、公开属性和私有字段隔离已由 Python 双客户端验证。

`@reload tables` 会先完整校验候选表，再更新场景。配置未变的自动放置点保留原对象，已关闭的自动放置点会退出。手动放置的对象若要改表，先将它移除。`@reload training` 只重新加载服务端自有的训练模块，检查处理函数后再切换。两者校验失败时保留原版本。

## 导入新表

[导表工具](../scripts/import_table.py)接收 JSON 行列表、以编号为键的 JSON 对象，或只含一条 `table = {...}` 赋值的 Python 文本。它只读字面量，不运行输入脚本。输入的行需要符合目标表结构。这里只导入已经整理好的本地数据，未批量转导客户端资源。

例如可用 `table = {101: {"npc": 15147, "text": "本地对话样例"}}` 作为 `dialog.py` 的内容。下面第一条只验证。第二条生成含有新表的候选配置文件，遇到已存在的文件会退出。确认后才将需要的表放入 `data/world.json` 并重载。导表不会自动启用对话业务。

~~~sh
python3 -B scripts/import_table.py dialogs dialog.py
python3 -B scripts/import_table.py dialogs dialog.py --out world.candidate.json
~~~

[导表复测](../runtime/HJYY-Dev/checks/m1-framework/table-check.log)在临时目录新增样例表，重新载入后原 NPC 保留。将模板引用改成不存在的编号时，服务端保留最后一次有效配置并记录缺表位置。

## 如何查缺口

- `world.jsonl` 记录视野变化、目标、放置点、模板、距离和已更新的字段名。网络写入成功只代表服务端已发出，需与画面交叉核对。
- `unknown_rpc.jsonl` 按通道、实体类型和方法编号汇总未实现的远程调用，记录参数类型和个数，省略参数值。`gaps.jsonl` 另记缺表、缺字段、资源和运行错误。频繁事件按第 1、2、4、8 次等记录，控制台 `@gaps` 查看出现次数最高的 30 项。
- [名称目录](../data/rpc_names.json)含 175 个补充方法名，其中 38 个来自本地观察且与同会话的服务端编号相符。名称只用于诊断。没有为未实现调用伪造成功响应，也没有自动执行同名函数。
- 第一次正式复测的 41 种未实现调用都能显示名称。重启后的 42 种中有 3 种未辨认。两轮去重后共 44 种。剩余编号为 818193785、1509534927、1993531744。控制台中显示名称不代表该功能可用。

## 数据与复验边界

日常库在 `runtime/data`，旧实验库在 `runtime/HJYY-Dev/server/data`，M1 仅使用 `runtime/HJYY-Dev/m1-server/data`。M1 日志在同级的 `logs` 目录。[原文件校验](../runtime/HJYY-Dev/checks/m1-framework/protected-final.log)和[备份清单](../runtime/HJYY-Dev/checks/m1-framework/backup-final.log)均通过。

[逐文件比较](../runtime/HJYY-Dev/checks/m1-framework/resources-final.json)确认归档的 369,766 个文件全部存在。369,762 个内容相同，3 个与开发包相同，补丁信息文件只差版本字段。模拟器多一个既有的离线启动设置。与历史记录一致。未连接实体手机、未清空游戏数据、未改写备份。实验结束时游戏、模拟器和服务端均已退出，端口映射已移除。
