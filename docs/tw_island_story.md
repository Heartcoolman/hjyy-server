# 沧海初章前六步（台服 63.1.1.79，独立安卓已验）

`xinshou_info[6].task_finish=15250`。在 `tasks[15250].post_task` 中按 `school_no=(6,)` 选 15400，逐项核对前后链接。六项均为 `task_type=1`、`parallel_universes=23`、`open_level=task_level=1`。15405 指向 15406，本段止于 15405。

独立安卓 A 从 26 步序章进入场景 23。初章六次交付各发生一次，实得 420 经验、10200 铜钱和两件装备。序章演练使用本机调级、调平手镯和定位，初章六步使用客户端交互和自动寻路。核对记录见本地 `runtime/HJYY-Dev/checks/overnight-1222/w5-island-chain.json`。

- 15400 的 `fetch_space_position` 在场景 23，`animation_no=(15400,)`、`animation_type=(1,)` 表示交付动画。
- 15401 的 `event_npc_no=need_event_no=515104`，事件位置与 15400 接取点相同，见 `npcs[515104]` 和 `pre_task_dialogs[15401]`。
- 15402 的 `letter_no=259` 对应 `task_letters[259]` 与 `task_letters_template[3]`，另有 `finish_task_dialogs[15402]` 自述。
- 15403 同时配置 `spaces.s23.trap[1]` 与独立的 `target_position`，`trap_necessary=1`、`trap_state=0`，另有 `slide_task_dialogs[15403]`。
- 15404 的 `finish_npc_no=15227` 对应 `finish_task_dialogs[15404]` 的颜笙和 `spaces.s23.npc[116]`。15405 在此处生成 `monsters[24050]`，`kill_special_monsters_no/num` 指定击败一名。
- 每项 `exp=70`、`gold=1700`。客户端 `task_manager.py:461` 汇总这两个字段。奇遇界面 `adventure_util.py:115` 按 `school-1` 取任务的 `reward_stuff_by_school_no`。15401、15405 第六栏分别为 `equips[101601]` 回风垣和 `equips[105601]` 回风袴，对应数量均为一件。
- 本服按已核对的字段拒绝额外消耗、奖励和新目标。`route` 检查门派分支、任务链接和六步共有条件，`stage` 在交付前核对单行及相关配置。调用方仍须检查序章历史、本人任务实例、场景和目标进度，并在同一事务内按原表发奖。
