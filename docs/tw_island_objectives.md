# 沧海任务目标（台服 63.1.1.79，独立安卓已验）

独立安卓 A 在 15402 读完信后退出，两端重启保留已读标记，点击任务直接开始独白。15403 自动寻路过桥先记进区，再记到点。15404 触发六句对话，随后进入 15405。任务结束时的本地人物显隐另见 [沧海初章战斗](tw_island_combat.md)。

- `tasks[15400..15405]` 仅供沧海门派 6 在场景 23 推进。15400 要看结束动画 15400，15401 在油纸包处触发 515104。后者的 pre_task_dialogs 属于接取，不是交付。
- 15402 的 letter_no=259。普通信件用 `task_letters[259].type=3` 取 `task_letters_template[3]` 的信纸。`state_open_letter.py:25–61` 与 `task_letter.py:235–240,325–330` 在关闭信件时执行回调。`TaskService.finish_open_letter:1746–1755` 向服务端发送 finish_task_open_letter(tid)，编号 1511240764。
- `avatar/tasks.py:56,59,78,98` 声明 finish_enter_trap、finish_dialog、finish_target_position、finish_open_letter 均默认 False，只发本人并保存，掩码 10。`task_const.py:24,37,39,63` 对应未完成错误码分别为对话 10、触发区 24、到点 26、读信 50。
- `state_navigate.py:363–365,776–780,860–863,1175–1178` 先打开信，再打开完成对话。`finish_task_dialogs[15402]` 的 type=2，两句独白的 npc_no 都为 0。`state_open_finish_dialog.py:39–40`、`npc_talk.py:819–843` 和 `task_service.py:1154–1161` 表明无人物时也会提交 finish_npc_dialog(tid)，再交任务。读信和独白各需本人上报，不校验人物距离。
- 15403 先进入 `spaces.s23.trap[1]`，再到任务的 target_position。`state_navigate.py:405–409,656–663,868–877` 优先导航到触发区。`task_checker.py:170–174,250–253` 分开检查两个标记。两点相距约 36.31 米，沿用水平半径 5、高度 1 的地面判定和本服到点容差 1.5 米。
- `task_manager.py:20–21,205–248` 在进区后按 trap_type=2 展示 `slide_task_dialogs[15403]`，trap_state=0 会重新启动导航。滑动对白无需额外提交完成对话。到点后 `state_open_finish_dialog.py:36–44` 上报位置再交任务。
- 15404 要与颜笙交谈。`spaces.s23.npc[116]` 是唯一 npc_no=15227 的实例。`state_finish_task.py:39–66` 和 `npc_manager.py:20,405–423` 按三维距离不超过 5 米检查。15403 终点距她约 4.02 米。
- 15405 需本人击败 24050 一次，按任务行领取经验 70、铜钱 1700 和本门派装备 105601。以上条件按顺序保存，重登不补写未完成的步骤。
