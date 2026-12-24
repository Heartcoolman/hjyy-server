# 金陵新号试玩（63.1.1.79）

- 仅限独立空白试玩库。新建时经正常选门派，建号等级 11，首包直接进入 scene_info[7] 的入口，重登读取正常存档。
- tasks[15250].post_task 接各门派初章。按现有主线候选排序取第一支，到十派汇合的 6020「打探消息」为止。关山没有 xinshou_info，只从公共出口 15250 开始。
- tasks[6020].target_space=7，目标为到达位置，下一条主线 2730 已标二章。11 级用于满足后续门槛。跳过记录只放入 tasks_finish_map，当前任务按 avatar/tasks.py 的 tasks_data 与 current_task_id 同步。
- 等级、选支与跳过均为试玩设置，不结算跳过的经验、货币、装备或奖励，不修改台服表。
- world_map.py:968、area_map.py:1286 按 world_map_data 的 scene_no、unlock_task_no 和地图车夫的 is_loaded、is_actived 选点。19 张有目的地，唐门、南疆缺场景号。按 apply_enter_space 换图，客户端缺资源仍会阻止发包。
- 使用 PYTHONPATH=src python3 -B -m scripts.jinling_trial 创建空库，按输出目录名用 --catalog-resume 或手机服 --resume 恢复。不得复制标记到其他存档。
