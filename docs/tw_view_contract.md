# 台服外观与背包字段核对

**版本为 63.1.1.79。当前状态为 server-only draft。** 普通包初始 40 格，任务包 25 格，装备包 30 格。外观表可查到各门派体型对应的编号。现有明文仍不能确定 dress_views、dress_pos 的键值方向，也无法证明 EquipView.index 等于 view_type。之前在本地预览里采用的结构不能据此认定为客户端协议。

## 证据范围

研究目录为相邻的 hjyy-server-research。主表位于 exported_tw_data/tables，补充表位于服务端的 runtime/HJYY-Dev/tw-typed-extra/tables。下文引用补充表时同时给出 tables_index.json 中的位置。编号和字段来自明文表。

调用名、方向、参数数量和下行声明均来自 exported_tw_data/rpc_catalog_full.json 的 by_name。已与 rpc_names_compat.json 的 names 核对，6,787 个名称完全一致。上行位置参数的数量来自 c2s_sample_callers，目录没有给出这些参数的运行时值。研究文档仅用于解释既有观察和属性声明。

tw_module_index.json 可定位模块和来源，但没有函数体。在台服 decoded/dis 的 34 份现成明文中，hexm__client__net__entities__player_avatar.dis.txt 第 1137 至 1162 行对应 player_avatar.py 第 221 行。该函数在 is_chiji_battle 成立时把 equip_views 加入待清理的根属性清单。这里未访问穿戴条目的键。当前明文不含下列属性定义和服务模块的完整正文，相关声明以 M2_GAMEPLAY_DATA_SPEC.md 的既有记录为限。

## 能确定的外观字段

- M2 第 88、131、141 行引用 hexm/common/property_define/other_avatar/equip_views.py 第 14 至 18、24 至 45 行以及两类角色的根属性声明。EquipViews 的 VALUE_TYPE 为 EquipView。dress_views 与 dress_pos 都是 Map，hide_weapon 默认 False，standing_version 默认 0。条目 index 默认 −1。这些字段对可见者同步且持久化。dyeing_param、attach_offset、dyeing_color 是没有持久化标记的 List。
- equip_views_keys 位于 HD/bin_table/index161#104。3,306 个整数键与 equip_views 完全重合，唯一列 view_no 逐行等于键。这确认了静态表的索引。M2 第 91 行另述 NPC 按 int(No) 读取外观表，不能把 NPC 的查表方法套用于玩家的穿戴属性。
- equip_view_suits[43].item_ids 为 175、176。两者在 equip_views 的 view_type 为 6、7，在 cloth_classify 的 category_order 分别为 201、202，来源物品 201043、202043 在 stuff_items 的 subtype 分别为 1、2。它们是三组含义不同的编号。cloth_classify 的 exclusion_category_id 确认 1 与 6、2 与 7 互斥。没有发现将任意一组编号写入 EquipView.index 的客户端赋值。
- 当前证据未给出哪个 Map 表示已穿状态，哪个表示已解锁状态，也未确定它们的键是外观号、部位号还是其他编号。不能由字段名推导两张 Map 互为反向索引。−1 是声明默认值，不能当作已装备时的 index。

### 门派和体型对应关系

补充表 equip_view_change_data 位于 HD/bin_table/index155#188。1,519 个主键都能查到 equip_views，每行 no 等于键。按 school_show 中的 22 种门派体型核对 school_门派编号_体型编号 和相应的 if_school_门派编号_体型编号_frozen，共 33,418 个位置。33,127 个位置填有有效外观号，冻结标记均为 0。其余 291 个位置没有填写目标编号，冻结标记均为 1。

| 来源外观号 | 华山体型 1 | 华山体型 0 | 云梦体型 0 | 云梦体型 2 |
| --- | --- | --- | --- | --- |
| 175 或 181 | 175 | 181 | 181 | 181 |
| 176 或 182 | 176 | 182 | 182 | 182 |
| 15 | 15 | 15 | 80 | 80 |
| 16 | 16 | 16 | 81 | 81 |

160、161 在这张转换表中整行缺失，不能当作已有行中的冻结状态。表里存在映射也不说明普通穿衣会自动转换，更不能授权另一件外观。以套装 43 为例，角色能否使用 181、182 仍需分别检查角色的实际持有情况。

## 普通包初始化与物品实例

M2 第 103 至 105 行引用 hexm/common/property_define/avatar/stuffs.py 第 643 至 675、709 至 716、890 至 897 行，指出初始容量读取 G.datam.stuff_config，扩容读取 stuff_conf_expand。补充表 stuff_config 位于 HD/bin_table/index141#56，共 37 行、8 列。其加载位置与 M2 第 219 行一致。

| 容器 | stuff_config 主键 | initial_num | num_cap |
| --- | --- | --- | --- |
| 普通包 | 2 | 40 | 2000 |
| 装备包 | 1 | 30 | 2000 |
| 任务包 | 3 | 25 | 未填写 |

bag_rule[2] 的 initial_num 为 15、num_cap 为 1,000。普通包有明确的 stuff_config 读取路径，不能拿 bag_rule 的数值代替。声明默认值、初始容量、已有角色当前容量是三个不同概念。没有据此覆盖任何存档。

- M2 第 103、129 行记载 normal_stuffs_data 仅本人可见且持久化，普通包 VALUE_TYPE 为 NormalStuff。StuffsBagBase.capacity 默认 0。普通包 initialized 默认 −1，auto_recycle_stuffs 为 CustomMapType，二者同步给本人。has_sync_to_homeworld 只在服务端保存。未证实初始化完成时 initialized 的取值、包元数据的实际编码位置以及客户端首次登录必需的字段集合。
- M2 第 104、268、285 行区分物品实例 ID、模板 No、格位 index 和操作读取的数量 wrap_count。普通物品的 stuff_add_ts 对本人同步且持久化，ts_got 仅服务端可见。现有明文未确定所有普通实例键的运行时类型和新物品时间字段的单位。已穿装备由 equips_data 读取，包内装备由 equip_stuffs_data 读取。
- 201099、202099 在 stuff_items 中的 wraplimit 为 1。201043、202043、201045、202045 的 wraplimit 为 10。这六种均能在 stuff_items 查到，均未在 equips 或 task_stuffs 命中。堆叠上限不能代替当前叠数，模板编号也不能代替实例 ID。
- stuff_items 有 18 行含 add_view，合计 36 个不同编号。36 个都能在 stuff_items 和 equip_view_to_items.unlock_stuff_no 找到，没有一个命中 equip_views 的主键。例如 stuff_items[3303503].add_view 给出 201688、202688，再由 equip_view_to_items 第 1650、1651 行关联到外观号。查表关系不证明使用一次会消耗几件或解锁多久。

### 安卓模拟器的容量、格位和数量

**普通物品的数量显示尚未通过。** 2026 年 12 月 22 日，台服 63.1.1.79 客户端在离线安卓模拟器中能显示物品图标和容量，但同一食品不同数量的角标都显示 1。普通包与任务包的底部数字仍为 0/40 和 0/25。以下按同日 M1f.01 记录区分各次观察。

1. 19 时 32 分，普通物品 `313001` 从 2 件增至 6 件，再加 9,999 件后，服务端保存两叠，分别为 9,999 和 6 件。[食品面板角标从 1 变为 2](../runtime/HJYY-Dev/checks/tw-live/shots/37-second-stack.png)。19 时 39 分的记录也显示自动恢复面板把两叠饭团标为 2。这个 2 无法区分直接统计两叠与两项各按 1 累加，不能据此推断面板的统计公式。
2. 金陵物品页最初没有物品图标，[任务包显示 0/0](../runtime/HJYY-Dev/checks/tw-live/shots/62-jinling-tasks.png)。只补容量后，[普通包显示 0/40](../runtime/HJYY-Dev/checks/tw-live/shots/75-capacity-0-a.png)，[任务包显示 0/25](../runtime/HJYY-Dev/checks/tw-live/shots/76-task-capacity.png)，图标仍为空。
3. 同一实例的映射键与条目内 `ID` 同时发送后，[普通包出现六个图标](../runtime/HJYY-Dev/checks/tw-live/shots/79-id-bag.png)，存档第 1 格落在屏幕第 2 格。保留原存档，只将发给本人的 `index` 减 1 后，[普通包六个图标](../runtime/HJYY-Dev/checks/tw-live/shots/93-slot0.png)和[任务包两个图标](../runtime/HJYY-Dev/checks/tw-live/shots/97-task-slot0.png)都从第一格开始。底部斜线前的数字仍是 0。
4. [同轮服务端数量记录](tw_contracts.md)中的四叠食品分别为 3、9,999、4、7 件，物品页四个角标各显示 1。可以确认图标、格位和容量的变化没有解决数量显示。该观察无法确定客户端接收后的实例值，也不能证明 1 是属性声明的默认值。

### 客户端读取数量的依据

- M2 第 268、276 行记载，`hexm/client/gui/controller/bag_new/stuff_decompose_float.py` 第 269 至 281 行在整叠出售分支读取 `stuff.wrap_count`。明文 `rpc_catalog_full.json` 中 `rpc_sell_stuff` 的三个上行调用点分别是这个模块第 279 行、`bag_batch_type.py` 第 977 行和 `stuff_service.py` 第 1396 行，三处均传两个位置参数。调用点目录没有给出实参表达式。可见已有材料支持客户端在该操作中读取这个属性，仍缺少它在 `NormalStuff` 中的定义、接收赋值过程和物品格角标的读取代码。M1 第 157 行的数量从 3 改为 2 是同步方案示例。
- `stuff_items[313001]` 来自 `HD/bin_table/index135#0`，其中 `wraplimit=9999` 是模板的堆叠上限。`food_display=1` 也是模板值，没有证据将它与角标的 1 对应起来。补充表 `runtime/HJYY-Dev/tw-typed-stuffs/tables/stuff_mp_hp_food.json` 的第 1 行 `stuff_no_list` 包含 313001。此表确认食品分类，未说明如何读取角色实际持有的件数。已导出的 73 张主表及六张物品补表中，均没有名为 `wrap_count` 的列。
- `runtime/HJYY-Dev/checks/entry-probe` 中七份脱敏 `.trace` 共 418 行，未记录 `NormalStuff`、`NormalStuffs`、`normal_stuffs_data` 或 `wrap_count`。`shape.trace` 第 3、7 行列出的 `capacity,count` 属于 `Tasks` 和 `JingMaiBag`。其中 `tasks_data` 是任务集合，与任务物品包 `task_stuffs_data` 不同。`total_size` 出现在容器长度方法的引用名里。M2 第 103 行另将 `total_count` 记为任务包的 Map。以上均未证明普通包有可直接写入的数量或已用格字段。

目前没有直接证据支持替换 `wrap_count`、增加同义字段、改用嵌套结构或写入新的包计数。要判断数量在哪一步发生偏差，仍需同一实例在客户端接收后的实际值及物品格读取该值的记录。底部计数和自动恢复面板各自的取值来源也需要单独核对。

### 服务端的容量与保存验证

M2 第 103 至 105 行记载 StuffsBagBase.capacity 的声明默认值为 0，仅本人可见且持久化。实验在 normal_stuffs_data 和 task_stuffs_data 内分别放置整数 capacity，值取上述 stuff_config 第 2、3 行的 initial_num。0 是声明默认值，不能据此将初始化后的容量设为 0。尚未开放扩容，因此已有字段必须是与对应初始格数相等的整数，遇到不一致的值就报错并保留原数据。

旧包缺少 capacity 时，校验和授予仍可按原格式操作。显式调用 initialize 时仅补上缺少的容量，保留物品实例、编号、数量和格位。重复初始化不会重排物品。item_entries 只跳过名为 capacity 的字段，其他键仍须通过实例校验。计算堆叠数、查找空格和判断包满时均不把容量算作一叠。重读保存字段后，仍要分别验证本人可以看到容量和物品，旁观者看不到这两个包。

本机测试分别放满普通包的 40 格和任务包的 25 格，多授一件时两包都保持原样。独立的 SQLite 内存测试先写入缺少容量的旧格式，再加载并初始化。此时只改变内存副本，下一次提交才保存容量。313001 原有 6 件，再授予 9,999 件后，新会话读到两叠，分别为 9,999 件和 6 件。本人投影中能看到两包和容量，旁观者投影中没有这两包。这里验证了服务端保存与恢复。安卓页面的数量仍待核对。

### 本机授予实验的范围

NormalItems 和 TaskItems 分别查 stuff_items 与 task_stuffs。只有表的整数主键与行内 no 一致且 wraplimit 是正整数时才能授予。普通模板 29,427 行中有 27,636 行符合这一条件，任务模板 319 行中有 317 行符合。普通物品 204001 和任务物品 409998 缺少 wraplimit，暂不接受。369001 同时能在玩具表和普通物品表查到，普通物品表给出 wraplimit 为 999。部分 stuff_config 行还列出 item_subtype，首次归入哪个专用包仍缺少对应的客户端判断。

本机实验按 stuff_config 的初始格数检查容量，没有开放扩容。普通条目只新增 No、index、wrap_count，任务条目另按 M2 第 103 行的默认值写入 remain_use_times。为了在本机区分同一模板的多个实例，实验沿用已有任务物品的 24 位随机十六进制字符串作为键，格位从 1 开始，优先补齐已有同类堆叠，再按空格顺序放置。这些选择仅用于独立试验，不表示已经验证客户端的实例编码、格位起点或自动整理顺序。普通物品不补未经核实的时间戳。拒绝操作时保留原数据。

task_stuffs[700203] 的 wraplimit 为 1、carry_max_num 为 3、cycle 为 1、cycle_max_num 为 1。现有文字和表格未给出周期起点和重置规则。校验已有持有量时只用 carry_max_num 检查持有上限。本机单次授予另以 cycle_max_num 限制本次件数，可以分三次各增加一件。这个实验不计算实际周期内已领取的数量，不能用于真实任务奖励领取。M2 第 103 行提到的 last_get_timestamp 和 total_count 暂不填入猜测值。

本机授予不会触发交易、使用、装备、外观解锁或向旁观者发送背包内容。普通包和任务包独立校验。持有来源物品不等于持有已解锁外观。

在服务端根目录执行 `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest -v tests.unit.test_real_items` 即可复验。测试为每个具备堆叠上限的模板单独创建空白内存状态并授予一件。另测已有堆叠、格位复用、容量不足、实例键冲突、本人和旁观者可见范围、保存字段和错误恢复。不会读取已有角色或写入实际存档。

## 穿脱与物品消息

上行调用点相对 hexm/client。下行声明来自 net/entities/avatar_members。表内数字为位置参数个数，参数类型只列实际下行声明。

| 用途 | 名称 | 上行参数个数 | 调用点 |
| --- | --- | --- | --- |
| 普通物品使用 | rpc_use_stuff | 1 | service/stuff/stuff_service.py 第 1125 行 |
| 批量使用 | rpc_use_stuff_multi | 2 | 同上第 1261 行 |
| 穿装备 | rpc_equip_stuff | 1 | 同上第 1392 行 |
| 脱装备 | rpc_take_off_equip | 1 | service/equip/equip_service.py 第 819 行 |
| 穿、脱外观 | rpc_dress_equip_view、rpc_take_off_equip_view | 各 2 | 同上第 882、886 行 |
| 活动穿、脱外观 | 同上两条 | 各 1 | gui/controller/festival_activity/mid_autumn_visit/mid_autumn_visit_main.py 第 341、344 行 |
| 通过装备穿、脱外观 | rpc_dress_equip_view_equip、rpc_take_off_equip_view_equip | 2、1 | service/equip/equip_service.py 第 515、519 行 |
| 套装 | rpc_dress_view_suit | 1 | 同上第 891 行 |
| 外观位置 | rpc_equip_view_no2pos | 4 | 同上第 2387 行 |

M2 第 272 至 275、391 行的既有观察将普通装备操作关联到实例 ID，将一般外观请求关联到 Nos 与 from_src。目录只证明这些调用及其参数个数。没有证据说明外观位置请求的四个参数如何映射到 dress_pos。

下行 rpc_stuff_operation_back 在 imp_stuffs.py 第 14 行声明，依次接收整数 action、整数 errcode、字典 extra_data。rpc_equip_take_off 在 imp_equips.py 第 24 行声明，只接收整数 err。第 38、42 行的 rpc_equip_view_hide_weapon_back 和 rpc_equip_view_switch_standing_back 也各接收整数 err。未见可据此确定一般外观穿脱成功、使用物品解锁或属性通知顺序的专用声明。

## 尚缺的直接证据

需要能看到客户端实际读写 dress_views、dress_pos 和 EquipView.index 的明文调用点，或能区分这些取值的离线实测记录。背包还需确认 NormalStuffs 首次填充、实例键类型和初始化标记的实际变化。在此之前，查表结果可用于核对候选编号和容量，不能将本地预览结构、角色授权或真实客户端穿脱成功视为已经验证。
