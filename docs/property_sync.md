# 属性同步内核与本地运行

同一角色使用本人、授权旁观者和存档三种视角。M0 发送本人进场快照。[M1 场景实验服](m1_framework.md)另有运行中属性更新、NPC 视野和独立 SQLite 存档。[双人实测](m1c_pair.md)覆盖两个 Python 客户端和两台安卓模拟器。安卓各显示一名主角、一名附近玩家和一个 NPC。

## 运行演示

~~~sh
cd ./hjyy-server
python3 -B scripts/demo_sync.py
python3 -B -W error::ResourceWarning scripts/run_e2e.py --all
~~~

[演示](../scripts/demo_sync.py) 对一个角色同时修改武器显示、轻功、物品数量和区域标记，用两个独立的接收状态回放差量，核对结果和新的全量快照一致。随后关闭并重开临时库，重试原请求。本人看到三个变化，旁观者只看到武器显示，区域标记没有发给任何人。物品仍有一件，操作不会执行第二次。

## 1. 规则与范围

依据 [M1 §§2–3](../../hjyy-server-research/M1_WORLD_AOI_SPEC.md) 和 [M2 §§2、4.1、5](../../hjyy-server-research/M2_GAMEPLAY_DATA_SPEC.md)。台服根类有 517 处常量声明，包含分支。国服参考的 591 处不能用作台服发送清单。首版手工登记测试所需子集，未把整棵属性树展开。将来导入声明时，要分开记录业务集合 SD、组件字段、实际实体挂载，展开继承和 VALUE_TYPE 后再按调用顺序应用精确的标记替换，保留构建版本与来源。

[schema.py](../src/hjyy/sync/schema.py) 用 Rule 约束类型、可空性、子字段和动态键。默认 SERVER_ONLY。每一层都须允许对应视角。MANUAL 为 0，不自动同步。OWNER 允许 OWN_CLIENT 或 ALL_CLIENTS，OBSERVER 仅允许 ALL_CLIENTS，STORE 逐层检查 PERSISTENT。附加用途标记不增加权限。未知字段、冲突权限、没有持久父级的持久子项、非法键或非有限浮点数均拒绝。适用范围限服务端内部已授权的接收对象。

[avatar.py](../src/hjyy/sync/avatar.py) 的样例路径采用离线内部形态。已观察到的字段和标记不能证明每个父容器在引擎中都有同样路径。

| 样例 | 本人 | 旁观者 | 离线存档 |
|---|---|---|---|
| equip_views.hide_weapon | 有 | 有 | 有 |
| dress_views 条目中的 dyeing_color | 有 | 有 | 无 |
| jump.JP | 有 | 无 | 有 |
| normal_stuffs_data 条目的 wrap_count | 有 | 无 | 有 |
| 物品的 ts_got | 无 | 无 | 本样例不存 |
| skill_runtime.skill2mf | 有 | 无 | 无 |
| skill_runtime.skill_rec、aoi_data.tag | 无 | 无 | 无 |

JP 的 -1 保留为尚未初始化的标记，不能用它给角色直接计算轻功消耗。身份根 base 与 attr 的可见性存在冲突。AVATAR 中的 base 对网络关闭，样例也不负责保存余额。真实档案仍由原有角色表负责。

### 安卓进场时的本人快照

[LOGIN](../src/hjyy/sync/avatar.py) 独立声明进场时可以发送给本人的字段。创建包核对观察者身份、运行期 GUID 和角色存档 ID。其他观察者看不到这些内容。主角的完整外观仅在校验完成后附加给本人。

| 字段 | 来源和当前范围 |
|---|---|
| hostnum、base.server_hostnum | 实例的服务器编号。创建 Account 时也单独发送 hostnum |
| base.nickname、level、school、body_type、face_info_version | 已选角色的身份与体型，均位于 base 中 |
| base.face_info | 仅映射已观察到的非空第二版二进制捏脸数据。旧测试字典仍保留在 appearance |
| base.GraphParameters | 空的动画参数表，客户端识别为 area_map |
| attr.HP、attr.HP_MAX | M0 每次进图使用 100。M1 初值是 100，重登优先读回实验存档 |
| tasks_data、tasks_finish_map | 仅允许空表，对应客户端 Tasks 与 FinishTasks。未实现任务条目和任务存档 |

两处任务脚本仍在初始化时抛出类型异常。检查已确认客户端可以读取这两个容器。后续应核对具体任务实例、模板和消费位置。不要给空角色虚构已完成的任务或奖励。

### 附近玩家的快照与私有字段

[LIVE](../src/hjyy/sync/live.py) 把 `base.nickname`、`base.level`、`base.school`、`base.body_type` 和 `equip_views.hide_weapon` 开放给附近玩家。真实生命值、背包、可选测试余额 `base.gold` 只发给本人。可选余额在已有存档中缺省，只有本机测试会赋值。单条更新中同时修改公开等级和余额时，两端对同一个 `base` 分别筛选子字段。重登时重新筛选。

M1c 只支持存活角色。旁观者首次收到的 `attr.HP` 和 `attr.HP_MAX` 恒为 1，避免缺字段时人物倒地。这个标记只添加在对方的创建包里，不写存档，不参与实际血量更新。捏脸数据、原始外观和账号资料不在旁观者快照中。

## 2. 修改与投递

1. 一个实体由一个写入者顺序修改。进入 [Properties.edit](../src/hjyy/sync/engine.py) 后写普通字典和列表，退出时校验整个草稿并和提交前状态比较。多次同键赋值只保留最终结果。父节点删除或清空后，已经失效的子项不进入修改列表。报错时原状态及版本保持不变。
2. [delta.py](../src/hjyy/sync/delta.py) 把操作表示成 SET、DELETE、CLEAR 和带原始键类型的路径。SET 可以显式置空。列表结构变化整体替换，清空单独处理。整批修改能独立回放，不直接采用网络操作编号。
3. 由场景服务校验实例和可见性后调用 join。每个接收者记录会话、实例代次、观察者 GUID、目标 GUID 和重入代次。相同会话重新进入会使旧代次失效。GUID 由服务器分配，不接受上报内容决定接收者权限。
4. 首次 prepare 生成全量，此后先按权限过滤，再和本接收者最后成功发出的内容比较。按视角复用本次计算结果，各接收者的消息彼此隔离。仅内部字段变化时旁观者没有消息。已检查版本与已投递版本分别保存，避免重复检查和版本跳跃。
5. 发送之前用 check_pending 复核代次、批次序号和内容。写入成功后调用 sent。它只表示写入成功，不推断客户端已经应用。失败时 invalidate 并重建快照，离开时 leave。进入压缩和加密流之后不再抽掉单独一帧。场景已失效时应舍弃尚未编码的批次。

首版使用普通字典和列表，在事务提交时比较修改前后内容。复制成本与当前状态规模相关。没有逐写拦截的 SyncDict 或 SyncList。运行中的 M1 每 100 毫秒检查每名观察者的可见范围和属性版本，未变化时跳过编码。将来可按组件缩小复制范围，保留“回放差量等于新快照”的测试约束。

## 3. 存档和重试

[store.py](../src/hjyy/sync/store.py) 按稳定实体 ID 读取 SQLite 状态。sync_state 记录数据格式版本、状态版本和类型化文档，sync_results 以实体和业务操作键唯一，保存每次请求的结果与投递状态。整数、文本、二进制键可共存。已删除的持久字段重载后不会被默认值补回，临时状态恢复初值。未支持的版本或未知字段会拒绝加载，保留原文档。

修改回调必须同步且仅修改草稿。在同一事务中检查重复请求与版本，写状态及结果，提交成功后才替换内存状态。即使没有属性变化，也为需要反馈的每个业务请求保留独立结果。先通知最新状态再发送对应提示。丢失回包可读 pending，重试原键读取旧结果，成功投递后标为 delivered。业务键须由调用方稳定生成且区分不同操作，不可仅按方法名去重。此机制防止重复执行，不能保证网络消息只送达一次。

M1 由已有的 SQLite 工作线程处理同一实验库中的属性和选角等级。写入成功后在事件循环更新角色，保留每个观察者上次已发的数据。命令中途取消会等待已提交的状态发布。控制台的 delivered 表示本地命令结果已交给调用方。网络写入及客户端界面更新另行验证。结果留存清理和正式版本迁移仍待设计。

## 4. 协议边界

[snapshot.py](../src/hjyy/sync/snapshot.py) 将待发的创建快照转换为 AoiProp，校验目标 GUID。主角与附近实体按不同接收权限构造快照。日志和测试中的版本号、收件身份、内部批次序号都不写入客户端消息。

[area_props.py](../src/hjyy/protocol/area_props.py) 区分创建包的顶层赋值和嵌套字段。整数、浮点数、字节串、列表、字典依次采用顶层 oper 6 到 10，嵌套 oper 34 到 38。RPC 参数列表和字典仍使用 44 和 45。创建前拒绝空值、非有限数字、非法键与编码后重名的键。

安卓实测下行方法 10 能实时刷新生命值、等级和武器显隐。生命值用 PropItem.path 的单项 attr、name 为 HP、oper 为 6，等级用 base 和 level，武器用 equip_views 和 hide_weapon。整组替换曾改变客户端数据，但界面没有跟着刷新。[live.py](../src/hjyy/sync/live.py) 对这些路径和 Python 测试中的余额发单字段赋值，其他变更按接收者权限重新投影受影响的顶层字段。同一顶层若有未确认路径，整组只发一次。动态列表、逐项删除、钱包和完整背包在安卓仍待验证。下行 9 的 GUID 属于观察者，下行 10 的 GUID 属于目标。

## 5. 测试入口

| 文件 | 用例 | 重点 |
|---|---:|---|
| [test_framework.py](../tests/e2e/test_framework.py) | 16 | 双端移动、视野重入、公开与私有属性、重试、取消、故障回滚 |
| [test_sync.py](../tests/unit/test_sync.py) | 13 | 权限、嵌套、清空、重建、投递失效、500 轮固定种子的修改与回放 |
| [test_sync_snapshot.py](../tests/integration/test_sync_snapshot.py) | 5 | 本人和两名旁观者快照、位置归属、键冲突、拒绝未验证增量、二进制捏脸 |
| [test_area_props.py](../tests/unit/test_area_props.py) | 4 | 创建操作类型、数字键、嵌套容器、错误值 |
| [test_sync_store.py](../tests/integration/test_sync_store.py) | 8 | 重试、事务失败、键类型、删除恢复、损坏数据、版本冲突 |
| [test_tw_selection.py](../tests/unit/test_tw_selection.py) | 5 | 门派模型组合、数据表校验、旧角色字段、连接标识 |
| [端到端选角](../tests/e2e/test_tw_selection.py) | 2 | 角色重登、更换实体编码、非法组合后重新创角、旧连接 ID |

其余用例及统计见[本机测试报告](test_report.md)。另见[资料复验记录](tw_offline_verification.md)和[安卓实测](emulator_offline.md)。
