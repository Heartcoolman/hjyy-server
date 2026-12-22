# 台服 63.1.1.79 的业务依据和验证边界

适用本机 `--catalog`。玩法在台服客户端跑通前均为 `server-only draft`。开发前先按[五条规则](../progress/development_rules.md)检查下述表和字节码调用点。原始推导保留在研究目录。Python 本地回归只能检查服务端行为。

## 读取数据

使用 `../hjyy-server-research/exported_tw_data/` 的 `tw_module_index.json`、`tables_index.json`、`rpc_catalog_full.json` 和 `exported_tables_manifest.json`。前两项记录全量模块与表位置。只按最后一项读取已导出的标型 JSON，用原版 `tw_table_loader.py` 还原类型。核对构建版本、主键、摘要、文件大小与行数。缺少主表或字段就报告具体缺口。额外真实表在 `runtime/HJYY-Dev/tw-typed-extra/` 下有独立清单，不能覆盖主表。测试配置、文档、目录中的其他文件均不构成业务数据源。

实际运行时共 73 张主表，加上 `tw-typed-extra`、`tw-typed-opening`、`tw-typed-stuffs` 三组的 15 张表，共 88 张。三组分别包含移动、容量和外观映射，功能开放条件，物品分类和操作。全部补充表的原始位置与文件摘要见[锁定清单](../data/tw_supplements.json)。[离线准备工具](tw_supplements.md)只会补装缺少的整组。切换时在后台读取校验，回到主循环后根据当前在线玩家和手动创建的 NPC 决定是否整体采用。已有人在场时不能改动计费、容量、场景移动限制等。

```sh
python3 -B scripts/prepare_tw_supplements.py
python3 -B scripts/prepare_tw_supplements.py --check
python3 -B scripts/verify_tw_tables.py --extra
```

## 调用和数据来源

- `rpc_catalog_full.json` 的 `by_name`、`by_index`、`c2s_sample_callers` 和 `s2c_decls` 用于追溯模块、行号、入参个数、声明类型和方向。`rpc_names_compat.json` 只作诊断。不能据名字自动开放调用、添加默认成功回包或推测不完整的样本。声明和调用点见 [RPC 核对](tw_rpc.md)。
- 世界频道的依据是 `chat_channel_params[3]`。`lv_limit=3`，`lv_fenduan=(10,20,200)`，`cd_fenduan=(60,45,30)`，`tongbi_fenduan=(2000,1000,1000)`。`tsf_tongbi_fenduan` 是另一列。`chat_send_message` 上行和 `chat_rpc_receive_chat_message` 下行分别查完整目录。原双安卓实测显示本人 `base.gold` 在 3 级的 1999 和 2000 之间出现发言门槛。`world_chat_ready_ms` 只在服务端存储由冷却字段计算出的下次发言时间，不进入任何客户端属性。等级档位等号归属要在 10、20 级分别测试。
- `school_show` 的 `bodytype` 对应 `model_id_login`。`scene_info[space_no]` 提供 `entrance`、`orientation` 和 `map_no`，不把其他实体落点当入口。`spaces.s74.npc[serial_id]` 的 `npc_no`、位置和朝向关联 `npcs`、`npcs_show`。`hexm/client/entity_new/npc/npc.py:19–21` 读取 `No` 和 `serial_id`。`tasks.create_local_npc` 等客户端创建引用必须排除。表内 `is_loaded` 不能单独证明由服务器创建。手动放置只是本地客户端验证，不自动批量生成。场景 2104 有 `level_min=160` 和组队条件，不能把调试传送当作正常进入副本。
- `move_speed[1]` 记录 `run`、`swim`、`riding_run`、`crash` 等动作速度。不能从中推出精确碰撞、反作弊、视野距离或气力值。实验服的视野和移动容差属于独立调试配置，不能写进策划表或当作真实战斗和移动规则。
- `service/stuff/stuff_service.py:643–675,709–716,890–897` 查 `stuff_config[2].initial_num`。普通包初始 40，`num_cap` 为 2000。任务包 `stuff_config[3]` 初始 25，没有明示上限。`bag_rule` 的数字不作为容量。`normal_stuffs_data`、`task_stuffs_data` 只向本人同步。实例键与 `No`、`index` 分开。`stuff_items[369001].wraplimit=999`，`task_stuffs[700203]` 的 `wraplimit=1, carry_max_num=3, cycle_max_num=1`，没有可靠的周期起点就不能推导累计终身上限。
- `other_avatar/equip_views.py:14–18,24–45` 声明 `EquipViews`、`dress_views`、`dress_pos`、`hide_weapon` 和 `EquipView.index`。`equip_views` 及 `equip_view_to_items`、`equip_view_suits` 只证明外观、来源物品及套装的关联。`equip_view_change_data` 是体型候选映射，不能假设自动转换或已拥有。未证实的键值关系不能作为持久化穿戴依据。详见[外观查表](tw_outfits.md)。

## 验收

### 普通文字的类型与上限

`chat_config_table[1].chat_word_limit_no` 用于世界和附近，`friend_chat_word_limit` 用于私聊。两列各为 99。依据是 `ChatService:1209–1223`，长度按解码后的字符计，服务端拒绝超长，不在这里复刻客户端的表情过滤。重载时两个限制分别核对，避免丢失屏蔽、禁言和待处理消息。

[常规面板](../runtime/HJYY-Dev/checks/tw-live/shots/135-chat-normal.png)和[浮窗](../runtime/HJYY-Dev/checks/tw-live/shots/136-chat-frame.png)当前都只显示昵称和单行内容。`hexm/common/consts/chat_consts.py:75–77,377,944–974` 给出普通消息 `MSG_TYPE_NORMAL=1071`，`msg_type` 位于序列化消息下标 2，和内容类别 `CHAT_CONTENT_TEXT=1` 分开。`gui/controller/homeland/house_manage/homeland_property_fee.py:86–89` 组合 `msg_type` 和 `sent_by_player=1`。使用这一已声明的普通类型与未显式传入类型的结果对照，不采用玩家传来的身份和头像。该类型是否改变界面显示须用台服客户端另验。

显式发送普通消息类型后，[两名角色头像](../runtime/HJYY-Dev/checks/tw-live/shots/143-cloud.png)、等级和昵称都能显示。点对方头像后，两端都在点击时刻多出一条脚本错误标记，没观察到向服务端查询角色的请求。`manager/chat_manager.py:655–743` 在主角分支取 `hostnum`，`chat_consts.py:944–974` 的消息里 `hostnum` 在下标 12。`engine/client/ClientEntity.py:211` 和已有登录时本人属性均提供本地服号。先对照真实发言里是否有同类型、同服号的字段，再单独用服务端本地服号验证。调试记录只允许显示已知字段的类型及相等与否，不记录聊天正文或身份值。绝不从用户提交的字段转发身份或传出登录编号。

### 金陵角色页复验依据

在金陵点击头像可以进入角色和物品页。`gameplay_opening_btn_rule` 的 `bag/dress` 条件不能外推到所有跳转。点击物品时客户端实发五次 `rpc_clear_up_stuff`，不据此猜测成功码。见[属性页](../runtime/HJYY-Dev/checks/tw-live/shots/57-jinling-loaded.png)、[任务物品 0/0](../runtime/HJYY-Dev/checks/tw-live/shots/62-jinling-tasks.png)和[分类页](../runtime/HJYY-Dev/checks/tw-live/shots/63-bag-category.png)。

- `hexm/common/property_define/avatar/stuffs.py:409–421,490–492,684–689,835–842,887–891` 明确 `StuffsBagBase.capacity` 是本人可见的持久化整数，必须与物品实例分开。只对普通包和任务包初始化 `stuff_config[2/3].initial_num`。24 位十六进制实例键是本机分配约定。混合字典需明确限制动态字符串键的取值范围，使其与 `capacity` 等命名字段不相交。未知键不受支持。
- `gui/controller/character_property/character_property_plus_exchange.py:85–96` 使用累计经验。角色页实测 40 级时为 −402500/57500，恰好对应 `player_exp_level[39].total_need_exp` 与 `[40].need_exp`。对本机调级命令和从未保存过累计经验的实验角色，取该等级起点为 `base.exp`，即当级 `total_need_exp - need_exp`，并与前一级累计值核对。只向本人同步并保存。本次不处理转生和经验奖励，不重写已有的同级经验。
- 食品由 `stuff_mp_hp_food[1/2].stuff_no_list` 和 `stuff_items[313001/314001]` 对应到绿饭团和腊八粥。`stuff_classify_type[2]` 指向 `stuff_classify_config[2]` 的时装外观分类。`stuff_classify_subtype` 使用 `type_subtype` 字符串键。分类不证明穿戴或者已解锁。

### 本机实例与请求核对

`avatar/stuffs.py:115–139,566–579,608–616` 以及金陵台服客户端实测支持条目内的 `ID`。同一份物品只加这个字段，图标从[空格](../runtime/HJYY-Dev/checks/tw-live/shots/75-capacity-0-a.png)变成[6 个图标](../runtime/HJYY-Dev/checks/tw-live/shots/79-id-bag.png)。普通包和任务包里存档索引 1 都落在第二格。下一次在投影时将本机从 1 起算的格位转换为从 0 起算的客户端格位，保留存档旧值。服务器上 `wrap_count` 为 3、9999、4、7 的物品仍各显示 1，暂不猜其他数量字段。

`service/stuff/stuff_service.py:1119–1125,1203–1257` 发 `rpc_use_stuff(ID)`。202043 和 700203 的实测上行均为单个字节串。`stuff_items[202043]` 的 `click_button_config=192` 关联 `stuff_button_config[192].button1_words`。该行 `shape_meshes_list` 依体型给出候选，再与 `equip_views[view_no].unlock_stuff_no` 和 `equip_view_to_items[view_no].unlock_stuff_no` 交叉核对。只记录已在本角色实例表中找到的模板号和候选外观号，未知实例不输出参数。`rpc_clear_up_stuff` 的依据是 `stuff_service.py:1471`，`rpc_gameplay_open_one` 来自 `gameplay_opening_service.py:178`。遇到未处理调用，仍保留原未实现日志，不回成功码。

### 序章接取实验

已实测 `INIT` 增量、重登和切图都未显示任务标题。`tasks[15229].init_cancel=1` 的语义未知，不能直接按字段名推断。第二轮本机诊断用同一角色、同一实例逐项比较。`@accept bag` 手动执行 `STATE_INIT=2` 到 `STATE_DOING=3` 的接取实验，`@track bag` 再独立设置 `Tasks.current_task_id` 为该实例号，分别观察增量和重登。`hexm/common/property_define/avatar/tasks.py:14–39,189–226`、`task_service.py:108–111,501–519,1056–1063` 给出字段、状态和实例查找依据。控制台不模拟用户实际点击，不声称发生过 `fetch_task`，也不回 `fetch_task_back`、推进目标或触发结算。仅对应独立实验库中的第一条记录。

详见[序章入口](tw_opening.md)。`hexm/common/property_define/avatar/tasks.py:14–39,189–226` 与 `service/task/task_service.py:501–519` 支持以任务实例 `ID` 查找 `No` 和 `state`，常规接取需要 `STATE_INIT=2`。`imp_tasks.py:324–330` 只给出 `fetch_task_back(ret:Bool,errmsg:Int)` 类型。还没有实证可据以发送成功码。`rpc_change_current_task` 的参数按 `task_service.py:108–111` 是含旧、新任务标识的一张列表。

`@offer bag` 和 `@offer dress` 只在本机控制台和独立实表库中使用。按 `gameplay_opening_btn_rule`、`chapter_task_end_no`、`tasks` 和触发点核对序章起点。取 `tasks[15229].open_level`、`parallel_universes` 和 `trap_space_no`，拒绝把有前置或门派分支的后续任务当作起点。按常规可接态测试，未断言原版创建角色后自动发放。实例键由本机分配，与 `Task.ID` 表示同一个实例，`No` 取自模板。本人可见并持久化，未接取则不更新追踪、不触发后继、不创建战斗或本地 NPC、不操作 `tasks_finish_map`。重复操作不得新增第二个实例。

### 追踪请求和到达记录

[重登界面](../runtime/HJYY-Dev/checks/tw-live/shots/118-after-track.png)出现了 15229 的任务目标。[点击标题](../runtime/HJYY-Dev/checks/tw-live/shots/119-tap-quest.png)后，`rpc_change_current_task` 只带一个列表，第二项与本人进行中的实例号吻合。依据 `rpc_catalog_full.json` 的 `2063436704` 记录和 `TaskService.set_doing_task_id` 第 108 至 111 行，列表是旧、新实例号，未追踪时旧值为空字符串。未见该方法的下行声明。`Tasks.current_task_id` 来自 `avatar/tasks.py:189–226`。

当前仅支持实表实验库中这条已接取的序章任务。本人实例和新值匹配、原追踪值一致时只改 `current_task_id`，通过已有的本人属性同步和存档机制发布。重复选中同一条时不写第二次。对外来实例、尚未接取、异常格式、切图中和旧值冲突，只记录分类，不输出实例号或参数。这些限制是本机支持范围。没有证据可就此推断普通任务能否跨图追踪，也不发送自造的成功消息。

[第一次点击](../runtime/HJYY-Dev/checks/tw-live/shots/123-track-tap.png)前，另一个角色只有进行中的任务，未设置追踪。客户端发来空旧值和本人实例，版本 57 变为 58。[重复点击](../runtime/HJYY-Dev/checks/tw-live/shots/125-track-repeat.png)时旧值只占一个字节，新值为当前已追踪的实例。旧值在这里的含义仍不明。仅在新值经过归属和状态检查且与当前实例完全相同时，将这种输入记录为重复选择。该分支只读，不用它建立或切换追踪。

`tasks[15229].trap_space_no`、`target_trap` 指向 `spaces.s74.trap` 的 `serial_id=7`。用其 `position`、`radius`、`height` 记录已通过移动校验的点与目标的水平距离和高度差。位置落在半径内只是观察结果。该任务未列 `need_event_no`，不能将触发点号、动画编号或 `spaces.s74.event` 的同号行当成任务事件。到达记录不能写入完成表或发放奖励。

新表缺失或检验失败时，保留上一份已验证的内存快照。所有查询只在本机终端运行。日志要区分客户端主动调用、静态候选、服务端已发送和界面已显示。真实台服客户端画面或可对应动作的日志必须能复核，不允许只凭接口返回成功或模拟端测试通过验收。
