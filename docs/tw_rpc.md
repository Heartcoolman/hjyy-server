# 台服 63.1.1.79 远程调用查询与核对

原始明文目录保留 6,787 个方法名及其编号。导出时的历史实验记录中 63 个不同实体调用编号均能直接查到，其中 m1g 有 51 个。之后 catalog-server 联调新增的 4 个未命中编号，已从台服归档另行核实动态调用。诊断名单本身不登记入站方法。

## 食物和药品设置的独立调用证据

运行 `python3 -B scripts/inspect_tw_archive.py --item-settings` 可复核[独立契约](../data/tw_item_settings.json)。状态为 server-only draft。
`bag/auto_food_setting.py:55,59,123,127` 分别调用四个界面设置函数。`playersetting/player_setting_service.py:17–20,75,84–98` 按前两级物品类型取名称，拼接 `rpc_set_%s`，随后调用 `getattr(avatar.server, func_name)(is_auto, rat, stuff_list)`。仅四个通过作用域、参数及转发链检查的入口可在实表模式修改本人属性。
`avatar/__init__.py:653` 和 `avatar/player_setting.py:17–46,115–144,167–174` 声明 `player_setting_data` 下四组本人持久字段。每组含自动开关、比例和四个有序物品编号，缺位补 -1。界面第 102–108、312–336 行把 0 到 10 的刻度除以 10。
界面第 476–494、538–548、695 行按等级、物品类别与持有量选取。药品核对 `stuff_subtype_map`，食物核对 `stuff_mp_hp_food` 与 `food_display`。旧槽缺货仍可保留。这里只保存设置，不自动消耗物品。下行动作码没有查到取值依据，暂不发送 `_back`，待安卓验证界面刷新。

报告保留 `resolved`、`unresolved`、`callback_candidates` 和原目录判断 `catalog_only_ok`。独立证据须同时匹配已登记模块、实表权限和签名，另列为 `verified_indirect`。总判断 `ok` 检查 `remaining_unresolved`，回调名称猜测不会减少该计数。

## 当时仅凭回调筛选的历史候选

本轮只读核对 `runtime/HJYY-Dev/catalog-server/logs/unknown_rpc.jsonl` 中的实体记录。2026 年 12 月 22 日 19 时 36 分的本机样本有 254 条，涉及 59 个不同编号。55 个可直接查到，余下 4 个各出现 5 次。20 条记录的 `positional_count` 都为 3，`keyword_count` 都为 0，`arguments` 的类型标签均为 `int`、`float`、`list`。只核对类型，不提取实参、账号和会话信息。

台服 `rpc_catalog_full.json` 的 `by_name` 和 `by_index` 可直接核对下列四个回调。声明均位于 `hexm/client/net/entities/avatar_members/imp_player_setting.py` 的 `PlayerAvatarMember`，类型为 `CLIENT_STUB`。下行只声明 `action` 与 `errcode` 两个 `Int`，不能推断上行的三个参数如何解释。

| 日志中的未命中编号 | 根据名称推测的上行候选 | 已确认的下行名称 | 下行编号 | 声明行 |
|---:|---|---|---:|---:|
| 1189085090 | `rpc_set_food_blood` | `rpc_set_food_blood_back` | 1976455782 | 11 |
| 593932299 | `rpc_set_food_magic` | `rpc_set_food_magic_back` | 722433682 | 15 |
| 1859001287 | `rpc_set_drug_blood` | `rpc_set_drug_blood_back` | 556185143 | 19 |
| 419142673 | `rpc_set_drug_magic` | `rpc_set_drug_magic_back` | 181979451 | 23 |

`RpcCatalog.callback_candidate(index)` 只用于这版完整目录。6,787 个名称中，2,130 个有下行声明，共计 2,168 条声明。对其中 1,036 个以 `_back` 结尾的名称，只移除一次末尾的 `_back`，再用既有 `calculate_rpc_index` 计算候选编号。655 个编号能直接查到已有方法，优先使用原记录。两个未直接命中的名称各有多处下行声明，不能唯一定位，也跳过。

只有原编号查不到、恰好一个名称匹配、该下行名称又仅有一处声明时，才返回一条 `status=unverified` 的注记。`index` 和 `candidate_name` 表示待核对编号和候选名，`callback` 保留下行的名称、编号、模块、类和行号。证据不足或编号类型不符时返回 `None`。完整目录仍缺这些上行名称的直接调用点，无法据此确认动态构造过程、参数规则或应答内容。

核对报告在 `coverage.all` 和 `coverage.by_lab` 的各项统计中另列 `callback_candidates`，每项附该编号的日志记录数 `records`。候选仍留在 `unresolved` 中，不计入 `resolved`。当时仅核对原目录得到 `ok=false`，现在该结果保留在 `catalog_only_ok`。

19 时 39 分复核同一份持续增加的日志时，实体记录增至 266 条，不同编号增至 60 个，直接命中 56 个。4 个未解决编号仍各有 5 条记录。单独扫描该实验目录时，汇总和分组报告中的候选一致。上述两次快照不相加。

## 导出时的复验范围

[核对报告](../runtime/HJYY-Dev/checks/tw-live/rpc-integrity.json)逐项比较了导出包内的名称索引、编号索引、兼容名称清单和项目的 [诊断目录](../data/rpc_names.json)。6,787 个名称与编号一一对应，未发现编号冲突。只读取明文目录及脱敏日志，没有运行导出包里的脚本。

| 范围 | 实体日志记录 | 不同编号 | 可查到名称 | 方向不符 |
|---|---:|---:|---:|---:|
| 全部本地实验 | 2,736 | 63 | 63 | 0 |
| 其中本轮 m1g | 241 | 51 | 51 | 0 |

历史日志按重复次数抽样。这些数字表示写入日志的记录数。核对时只统计 `channel=entity` 的整数编号，独立比对每个编号在导出包中的归属和出现条数，不使用历史猜测的名称、实参或会话号。

## 哪些证据完整

- 4,657 个名称只有上行证据，2,048 个只有下行证据，82 个同时有两种方向的证据。
- 导出包统计了 6,609 处上行调用，实际列出 6,260 处详情。19 个方法的样本未列全。参数数量只描述能看到的样本。
- 导出包的 2,168 条下行声明中，有 10 条的参数名数量和类型数量不一致。接口分别保留两个列表，避免丢掉没有对应名称的类型。声明中有 2,156 条标为 `CLIENT_STUB`，另有 9 条 `SERVER_ONLY`、2 条 `CLIENT_SERVER` 和 1 条 `CLIENT_ONLY`。使用时要同时核对声明类型和实体。
- 内置的 54 个协议标签中有 53 个能在导出包中查到。`client_sync` 有双向证据，`client_sync_with_errcode` 缺少对应记录。

核对了 10 个账号或通用入站方法及 11 个角色成员方法。两种参数差异保留在报告里，未改动签名校验。

| 方法 | 已登记的位置参数个数 | 明文调用样本中的位置参数个数 |
|---|---|---|
| `player_login` | 1 或 2 | 1 |
| `space_sync_not_download` | 1 | 0 或 1 |

## 查询一个方法

在服务端根目录使用 `PYTHONPATH=src:.`，初始化 [RpcCatalog](../src/hjyy/diagnostics/rpc_catalog.py) 一次后即可复用。未找到时 `get` 和 `describe` 都返回 `None`。整数查编号，字符串查名称。

```python
from pathlib import Path
from hjyy.diagnostics.rpc_catalog import RpcCatalog

root = Path('../hjyy-server-research/exported_tw_data')
catalog = RpcCatalog.load(root, compat=Path('data/rpc_names.json'))
method = catalog.get('chat_send_message')
assert method is catalog.get(method.index)
summary = catalog.describe(method.index)
samples = method.c2s_sample_callers
declarations = catalog.get('chat_rpc_receive_chat_message').s2c_decls
hint = catalog.callback_candidate(1189085090)
assert hint['status'] == 'unverified'
assert catalog.get(hint['index']) is None
assert catalog.get(hint['candidate_name']) is None
```

`describe` 返回新的可序列化摘要，只包含方法标识、方向、参数信息和调用计数。要看完整声明时，`s2c_decls` 保留相对模块名、类名、行号、声明类型和两份参数列表。上行的 `c2s_sample_callers` 提供相对模块名、作用域、行号、调用形式、位置参数数与关键字参数数。目录不注册处理函数，也不为未实现的方法构造回复。

## 重新核对

[核对工具](../scripts/verify_tw_rpc.py)默认向终端输出 JSON。可用 `--report` 指定一个新文件，已有报告不会被覆盖。新增实验记录会影响样本条数，报告另列与导出时相比新增和缺失的编号。

本轮回调候选复验运行了 `tests.unit.test_rpc_catalog` 和 `tests.unit.test_full_catalog` 两组，共 15 项通过。测试核对直接命中优先、同名多处声明、目录不全、候选与正式名单隔离，以及候选仍计为未解决。测试通过与日志中还有 4 个未解决编号是两项独立结论。

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -B scripts/verify_tw_rpc.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -B -m unittest -v \
  tests.unit.test_full_catalog tests.unit.test_rpc_catalog tests.unit.test_tables
```

[新增的 5 项测试](../tests/unit/test_full_catalog.py)使用自造数据，检查双向索引、方向与参数计数、只读查询、日志过滤、缺失记录和执行权限。与已有测试合跑共 19 项通过。

旧的片段收集工具已停用。[诊断名单工具](../scripts/build_rpc_catalog.py)只用用户明文包中的 `rpc_catalog_full.json` 和 `rpc_names_compat.json`，核对本版 6,787 个名称、2,168 条下行声明和 6,609 处上行调用。运行 `python3 -B scripts/build_rpc_catalog.py` 可核对已安装的名单，`--check` 可指定其他 JSON 文件，`--output` 只写新文件，`--stdout` 只输出名单。日志仅供统计，不向名单添加名称。[真表测试](../tests/unit/test_rpc_catalog.py)替换旧收集测试后，上述三组共 20 项通过。名单核验没有新增可执行接口。
