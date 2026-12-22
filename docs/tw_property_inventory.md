# 台服属性目录和明文字节码核对

本页记录台服 `63.1.1.79` 的静态证据。状态为 `server-only draft`，没有启动客户端。目录中有多少模块、能读到多少正文、能确认多少属性声明分别计数。

## 输入范围

- 按 `exported_tw_data/tw_module_index.json` 的 `build`、`stats`、`path_to_key` 和 `key_to_meta` 逐项核对。正反两向均有 62,405 个不同路径。`hexm/common/property_define/` 下共 642 个模块，含包入口。其中 `avatar/` 412 个，`other_avatar/` 101 个。文件名用于定位，不代表属性名。
- 只读取 `decoded/std27_pyc/` 中已提供的标准 Python 2.7 明文文件。目录中的文件名把原路径的分隔符换成两个下划线，并把 `.py` 换成 `.pyc`。例如 `hexm__client__net__entities__player_avatar.pyc` 对应 `hexm/client/net/entities/player_avatar.py`。匹配以完整正向映射为准，避免误拆 `__init__`。
- 文件头前四字节须为 `03 f3 0d 0a`，第九字节须为代码对象标记 `c`。复用既有 `Marshal2Reader` 静态读取标准代码对象，要求恰好读完整个文件。逐层对照内嵌源路径，按标准 Python 2.7 指令长度和 `firstlineno`、`lnotab` 定位行号。比对仅确认路径及正文格式。索引中的大小描述原资源，不能证明标准化文件与原资源逐字节相同。
- 目前 34 个文件的头部和顶层源路径均可核对，642 个属性目录模块都没有对应明文。在 61,763 个目录外模块中，只有 32 份文件的全部代码对象都与索引路径一致。`channel/client/login/login_sdk_sa.py` 有 10 个嵌套代码对象路径不一致，`hexm/client/manager/serverlist_manager.py` 有 3 个。这两份整文件排除，只保留来源异常的数量，不采用其中任何声明或调用。路径差异本身无法确定产生原因。
- 其余路径仅凭索引不能认定为属性消费者。无正文、正文读取失败和正文已解析分别标记。工具不读取归档或其他格式的资源，不导入、不执行待检查的字节码。

## 如何认定声明

`engine/common/classutils.py` 第 346 行声明函数 `Property(name, default, flag, delay)`。函数定义本身不计入属性声明。其余模块中须有从 `common.classutils` 导入 `Property` 的直接证据。类体由构造代码对象的 `MAKE_FUNCTION`、零参数 `CALL_FUNCTION` 和 `BUILD_CLASS` 确认。方法与函数按各自代码对象和所在作用域记录。

类体声明须能连续核对 `LOAD_NAME Property`、第一个字符串实参、其他可辨认的实参、定长 `CALL_FUNCTION` 和丢弃该次返回值的 `POP_TOP`。只接受直接位置参数及可核对的简单载入、取属性和按位或表达式。动态构造、间接调用、别名和未能辨认的表达式不补猜。声明仅给出名称、类、位置和实参数量，不给出默认值、持久化标志、可见范围或运行时值。

| 正文路径 | 类 | 声明名 | 源行 | 实参数量 |
|---|---|---|---:|---:|
| `engine/client/ClientEntity.py` | `ClientAreaEntity` | `_spaceid_` | 114 | 3 |
| `engine/client/ClientEntity.py` | `AvatarEntity` | `hostnum` | 211 | 3 |
| `engine/client/ClientEntity.py` | `AvatarEntity` | `crossservering` | 212 | 3 |
| `hexm/client/net/entities/npc.py` | `Npc` | `No` | 17 | 2 |

这四处都在属性目录之外。引擎模块第 11 行和 NPC 模块第 6 行能核对导入来源。`hexm/client/net/entities/avatar.py` 第 10 行也导入同一函数，但仅有导入不能算声明。

## 如何认定调用和引用

从 `hexm.common` 导入 `property_define` 后，模块直接调用 `property_define.Properties(组名)`，可以确认该处请求了属性组。当前 `hexm/client/net/entities/` 下的 `avatar.py` 第 48 行和 `player_avatar.py` 第 24 行请求 `avatar`，`npc.py` 第 14 行请求 `npc`。这些记录不能说明具体组里含有哪些字段。

对照属性目录文件主名和本次关注的四个名称，分别记录字符串常量实际载入和属性读写的位置。其他常量、文案和对象值不写入报告。静态同名引用不能证明发生了属性同步。`PlayerAvatar.call_client_clear_tiaoping_property` 从第 221 行开始，第 225 行判断 `is_chiji_battle`，第 226 行把字符串 `equip_views` 传给 `prop_names.append`。这里只能确认清理列表里用了这个名字。

## 还要查哪些正文

下表中的定义均相对 `hexm/common/property_define/`。待查模块相对 `hexm/client/`。这些位置已由全量索引确认，路径只用于安排下一次查证。

| 关注点 | 定义位置 | 待查模块 |
|---|---|---|
| `tasks` | `avatar/tasks.py` | `net/entities/avatar_members/imp_tasks.py`、`service/task/task_service.py` |
| `stuffs` | `avatar/stuffs.py` | `net/entities/avatar_members/imp_stuffs.py`、`service/stuff/stuff_service.py` |
| `equip_views` | `avatar/equip_views.py`、`other_avatar/equip_views.py`、`monster/equip_views.py`、`npc/equip_views.py` | `net/entities/player_avatar.py` 有清理引用，仍需找到穿戴和读取条目的调用点 |
| `gameplay_opening_service` | `avatar/gameplay_opening.py` | `service/wanfa/gameplay_opening_service.py`、`service/wanfa/gameplay_opening_config.py` |

现有正文无法独立核对任务容器的键、进度字段和初始化，背包内物品实例与格位的对应关系，外观条目中 `dress_views`、`dress_pos` 的键值方向及 `index` 的含义，也不能核对功能开放判定入口、条件和返回值。服务名与同名属性分别查询。四类缺口都不能由静态策划表、函数名、索引路径或历史说明代填。

## 复验和报告

在服务端目录运行以下命令。省略 `--report` 时只向终端输出统计。后续在同一目录提供相同格式的标准文件后，可重新运行清点。

```sh
python3 -B scripts/inspect_tw_properties.py --report
PYTHONPATH=src:. python3 -B -W error::ResourceWarning -m unittest -v tests.unit.test_property_inventory
```

结果位于 `runtime/HJYY-Dev/checks/tw-live/property-inventory.json`。`property_modules` 列出 642 个路径的读取状态，`modules` 保留实际匹配文件中的代码对象、调用和引用位置，`consumers` 仅列直接请求属性组的调用点。`topics` 把待查路径、同名声明和同名引用分列。引用中的 `offset` 是所在代码对象的字节偏移。未命中表示在本次输入和识别范围内没有直接证据。

本轮 32 份完整匹配文件中有 58 个类体、763 个类内方法、155 个其他具名函数、48 个 `<lambda>` 和 15 个表达式代码对象。表达式包含 8 个 `<genexpr>` 和 7 个 `<dictcomp>`。另有 171 处名称匹配，其中 143 处是属性读取，28 处是字符串载入。这些数字没有计入任何游戏业务的完成度。
