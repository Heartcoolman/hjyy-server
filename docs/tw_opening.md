# 背包和衣柜的直接按钮与序章任务

台服 `63.1.1.79`，`server-only draft`。这里只核对本机明文表，查询不读角色存档，不创建实体、不提交任务、不发奖，也不改变按钮。尚未验证安卓客户端在完成序章后怎样更新界面。

本轮安卓模拟器另有一条实测结果，玩家在金陵可以点头像进入物品界面。下文的开放条件只对应 `bag` 和 `dress` 等直接按钮。能从头像进入物品界面，不能据此判定直接按钮已开放、任务已经交付或衣柜可用。

## 按钮引用了哪条规则

[补充表清单](../runtime/HJYY-Dev/tw-typed-opening/exported_tables_manifest.json) 中的 `gameplay_opening_btn_rule` 以字符串 `button_id` 为键，共 71 行。用其 `id` 查 `gameplay_opening_rule` 的 125 行，71 行逐字段相同。下表中「未列」表示该行没有这个字段。

| button_id | id | level | need_task | hide | skip | notice_mode | unlock_mode |
|---|---:|---:|---:|---:|---:|---:|---:|
| bag | 40 | 1 | 15250 | 0 | 1 | 5 | 未列 |
| dress | 39 | 1 | 15250 | 0 | 1 | 5 | 未列 |
| cloakroom | 149 | 40 | 未列 | 0 | 1 | 1 | 0 |

直接索引里共有 11 个按钮引用任务 15250。`dress` 和 `cloakroom` 是两个键。另有 `equip`、`group`、`master`、`making`、`skill`、`mingge` 各自对应多条同名规则。查询按按钮索引取整行，另列全部同名 `rule_ids`，不猜优先级或组合关系。保留原表存在的等级、任务、时间、收纳、显示及提示字段。缺字段不补默认值。

同批的 `unlock_buttons` 和 `unlock_buttons_data` 分别按 `UI_name` 与 `id` 索引，各有 25 行。前者只有 `friend` 和这 71 个按钮键同名。`function_button_config` 的 37 行中有 10 行的 `button_name` 和按钮键相同。两类同名结果只列编号，均未直接命中 `bag` 和 `dress`。这些表无法单独说明 `skip`、`hide` 或任务完成状态在界面中的判断顺序。

## 沿任务 15250 向前查

依据[主表清单](../../hjyy-server-research/exported_tw_data/exported_tables_manifest.json)，`chapter_task_end_no` 按 `task_finish` 索引。键 15250 对应序章，`id=1`、`type=1`、`task_start=15229`、`task_finish=15250`、`record_count=10`，此行没有 `task_final`。计数含义待查。`tasks` 中有 571 行写着 `chapter_no=1`，仅按章号筛选会混入其他任务。

按 `tasks.no` 查到 15250 行的 `open_level=1`，直接前置是 15248。只沿 `pre_task` 逐级回查，含目标共有 42 个任务、57 条「前置 → 后续」关系，均能由前置行的 `post_task` 反查。唯一没有前置的任务是 15229。42 行均写有 `parallel_universes=74`。

15252 和 15236 各列出九个前置，前置行的 `school_no` 分别覆盖 1 至 9。两个汇合点均未写 `pre_task_num`。15250 的十个直接后续则覆盖门派 1 至 10。无法从这里推出九条都要完成、任选其一，或门派 10 应该走哪条线。查询列出所有分支，只把直接后续单列在图外。

## 从直接按钮查到起点

`Opening(tw).start('bag')` 和 `start('dress')` 先按按钮主键取 `need_task`，再查 `chapter_task_end_no[need_task].task_start`。这条路径指向 `tasks[15229]`。只按原表查找，缺少章节终点时不从门派或等级推算起点。

- 起点的 `chapter_no`、`task_type`、`open_level`、`task_level` 均为 1。没有 `pre_task` 或 `school_no`。按 `post_task` 先后可查到 15251、50591。任务 15229 的 `task_target_str` 提示在附近探索，另有 `trap_name` 和 `defined_show_type`。查询从明文表读取这些指引，文案可能与台服界面用字有差异。此行缺少 `auto_go`、`target_space`、`target_position`、`target_position_yaw`。到 50591 才看到独立的目标坐标，不能把它移到起点。起点的 `animation_no` 是 15226，`animation_type` 是 2，播放时机待验。
- 第一次分支从 50591 分出，在 15252 汇合。第二次从 15235 分出，在 15236 汇合。下列编号按 `tasks[前置任务].school_no` 和 `school_show.id` 核对。两处的每条分支都可以沿 `pre_task` 找到各自的分出点，也能沿 `post_task` 找到汇合点。

| 门派号 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 15252 的前置 | 15230 | 15231 | 15232 | 15233 | 15234 | 15260 | 15255 | 50590 | 80257 | 未列 |
| 15236 的前置 | 15237 | 50609 | 50610 | 50611 | 50612 | 50613 | 50614 | 50615 | 50616 | 未列 |

### 起点的四种位置

| 证据 | 场景 74 中的坐标 |
|---|---|
| `scene_info[74].entrance` | (416.635, 58.157, 324.037) |
| `spaces.s74.trap[7].position` | (421.947, 58.654, 326.714) |
| `tasks[15229].battle_npcs_pos` 中 15908 的位置 | (419.691, 58.656, 327.749) |
| `spaces.s74.npc[66].position`，模板 15908 | (416.234, 59.012, 329.684) |

`parallel_universes`、`trap_space_no`、`battle_npcs_world` 都是 74，`scene_info[74].map_no` 对应 `map[78]`。任务的 `target_trap=7` 按场景触发点表的 `serial_id` 核对。任务行的 `trap_type=2`、`trap_state=1`、`trap_necessary=1` 与触发点行的 `type=0`、`radius=1`、`height=1`、`always_live=1`、`is_loaded=1` 分开保留。不能把两个类型字段互换，也不能把同号的导航点或事件行当作目标。触发点的形状、哪一端判定到达、到达后上报什么，都待实测。

起点 `create_local_npc` 列出 93668、93669，对应 `spaces.s74.npc` 的 88、89 号点。战斗字段 `battle_npcs_no` 列出 15908。三者都能按 `npc_id` 查到 `npcs` 与 `npcs_show`，也都能匹配到 `is_loaded=0` 的静态点位。仅凭这一标记无法确定服务端应创建它们。`task_create_npcs` 没有 15229 这一行。

## 最小任务实例的证据边界

对照[任务契约第 289 至 313 行](../../hjyy-server-research/M2_GAMEPLAY_DATA_SPEC.md#L289-L313)、[主表清单中的 73 张表](../../hjyy-server-research/exported_tw_data/exported_tables_manifest.json)及[完整调用目录](../../hjyy-server-research/exported_tw_data/rpc_catalog_full.json)。目录与[名称清单](../../hjyy-server-research/exported_tw_data/rpc_names_compat.json)同为 6,787 个名字。静态表提供模板和关系，无法给出某个玩家的实例编号和接取状态。

| 客户端读取项 | 已核实的用途 | 仍需确认 |
|---|---|---|
| `tasks_data` 与 `Task.ID` | `Tasks.VALUE_TYPE=Task`。服务按 `tasks_data_wrap.get_item_by_ID(tid)` 取实例，即便从模板发起也传实例 ID | 容器的实际键、实例 ID 格式和生成规则 |
| `Task.No` | 对应模板主键 `tasks.no`。本次起点为 15229 | 仅有模板号能否触发客户端初始化 |
| `Task.state` | 默认 `STATE_TEMP=-1`，常规接取检查 `STATE_INIT=2`，常规推进检查 `STATE_DOING=3` | 首次进入序章是可接、自动接取还是另有初始化过程 |
| `Tasks.current_task_id` | 容器上有当前追踪标识。切换时上行携带旧、新两个值 | 首屏是否必须设置，如何与容器条目一起传输 |
| `tasks_finish_map` | 服务先按模板号检查完成记录，命中时展示完成状态 | 真实交付条件、记录值结构及刷新次序 |

属性依据是 `hexm/common/property_define/avatar/tasks.py` 第 14 至 39 行和 189 至 226 行。初始化事件见 `imp_tasks.py` 第 316 行。这里的最小观察对象是能按 ID 查找、带有 `No` 与 `state` 的一条任务实例。没有证据证明仅靠这三个字段就能在客户端显示。不能用完成记录代替首条任务，也不能把 15229 直接当作实例 ID。

上行调用点来自 `hexm/client/service/task/task_service.py`，下行声明来自 `hexm/client/net/entities/avatar_members/imp_tasks.py`。

| 方向 | 调用及索引 | 证据 |
|---|---|---|
| 上行 | `fetch_task` 2083316197 | 第 507、517 行各传一个实例 ID |
| 上行 | `rpc_change_current_task` 2063436704 | 第 111 行传一个含旧、新 ID 的列表 |
| 上行 | `try_finish_task_event` 713604092、`finish_task_position` 643803806 | 第 1063、1518 行各传一个参数，尚未证明第 7 号触发点使用其中任一条 |
| 下行 | `fetch_task_back` 1718056324 | 第 324 行只收 `Bool, Int`，没有任务实例 ID |
| 下行 | `finish_task_event_back` 1203527276、`task_event_from_server` 1759975986 | 第 349、378 行分别声明 `Bool, Int, Str, Dict` 与 `Str, Dict, Int, List`，事件本身不能证明已存档 |

目录中 `on_enter_cubetrap` 和 `rpc_trigger_interactive_trap` 均只有下行声明。不能凭名字将它们当作起点到达的上行消息。对话结束后的提交还受本地开关控制，下行完成回调也有独立开关。查表阶段不模拟这两种开关，不推送事件或完成记录。

## 关联实体与缺口

- [场景查询](tw_scenes.md) 按 `tasks` 的 `create_local_npc`、`battle_npcs_no`、`event_npc_no` 等字段和 `task_create_npcs[任务号].npc_list` 区分来源。序章共涉及 21 个不同的 NPC 编号，均有 `npcs` 模板。515101 未匹配到可用的 `npcs_show.model_id`。场景 74 能找到其中 12 个编号的固定位置。另有 3247、3248、3249 在场景 10、6000、6001 各有一个点位，不能用作序章的生成坐标。任务 15240 引用本地 NPC 15147，场景 74 的第 63 号点也引用它。任务 15250 对应的 `npc_list` 仅列 3248、3249，没有坐标。仅凭这些引用无法确定创建方、时机或位置。
- 16 个任务的 `trap_space_no` 与 `target_trap` 对应 `spaces.s74.trap` 中 8 个不同的 `serial_id`。另有 5 个任务引用 14 个不同的 `kill_special_monsters_no`，在 `monsters` 与 `monsters_show` 均能按 `No` 找到。触发条件、战斗结算和刷怪次序待验。
- `Opening(tw).button('bag')` 查单条索引及章节终点，`Opening(tw).chain(15250)` 查前置图与实体关系。结果可直接转成 JSON。图中缺行、无对应后续、环路及未找到的实体单独列在 `gaps`。例如原表 14842 指向自身，14244 引用查不到的 1424114242。保留原编号，不拆分或猜测修正。

## 读查询结果

`start` 中的 `id` 是按钮规则号，`task` 是章节起点模板号，`need_task` 是按钮引用的终点。`guide` 从起点任务行读取 `task_name`、`scene_name`、`task_target_str`、触发点与动画字段，`scene` 只取场景入口及地图编号，`trap` 只取对应场景触发点。`battle` 保留任务中的战斗位置、数量、朝向与原始类型，`npcs` 按模板列来源和静态点位。`branches` 列明各汇合点的前置与分出点。`gaps` 将整条链的问题、起点缺少的指引字段、门派表中有而分支未列的编号、仍需观察的行为分开记录。

`edges` 每项依次为前置任务号、后续任务号。`schools` 每项依次为任务号和原表门派列表。`target_npcs` 只看目标任务，`npcs` 按引用字段汇总整条前置链。`npc_points` 每项依次为 NPC 编号、场景号、点位序号。`traps` 每项依次为场景号和触发点序号。`gaps.no_pre_task_num` 表示多前置行没有计数字段，不能据此认定角色被卡住。

本机核对可在服务端目录执行 `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -B -m unittest -v tests.unit.test_opening`。后续需要分别观察不同门派接取和交付时的任务记录、按钮刷新时机，才能决定服务端需要同步哪些状态。
