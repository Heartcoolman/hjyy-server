# M2c.03 一人一狗

台服 63.1.1.79 本机归档，server-only draft。待安卓核对林客交互、弹窗与采集条。

* `spaces.s5.npc[663]`、`npcs[3669]` 为江南林客，`is_loaded=1`、`is_battle_type=1`。
  `net/net.py:63`、`net/entities/battle_npc.py:41,54` 指向 BattleNpc。
  本机控制台在地图 5 可用 `@tp point663` 前往该坐标，仍须对话与概率判定。
  `battle_npc_service.py:25,31` 的 chat_with_npc_begin/end 均传 npc_id 和 npc_no。按 npc_manager.py:405 校验三维距离 5。
* `adventure_trigger[chat_npc_3669]` 和 `group_list_262` 均指向 295，`adventure[295]` 的 percentage 为 0.3、try_times 为 1。
  `adventure_task_to_idx[5292]` 反查一致，任务要求等级 68 到 200、地图 5。暂按一次有效对话结束判定一次，不推定 cd_time 单位。
* `common/consts/adventure_consts.py`、`adventure_service.py:21–34,128–133`、`adventure_tips.py:175–182` 对应
  adventure_do_event({event:1,errcode:1,data:{idx,expire_ts}})、adventure_confirm_trig(idx[,opt]) 和确认事件 3。
  等待期采用 DEFAULT_EXPIRE_TIME 300 秒。仅接受后加任务，拒绝、过期不发任务。
  `avatar/adventure.py:17`、`adventure_util.py:76,95` 按角色保存 waiting_adventure、happened、finished 等，最终完成另看 finally_finished。
* `adventure_tasks[295]` 与 adventure_reverse_tasks、tasks 前后置相符，依次 5292–5313。
  `task_manager.py:331,717,819` 创建任务后检查 pre_task_dialogs，5292 有 type=1 的独白。
  `state_finish_task.py:29`、`npc_talk.py:788,822`、`task_service.py:1146–1154` 在 type=2 的 finish_task_dialogs 后发送
  finish_npc_dialog(tid)、finish_task(tid)。林客当面交谈与采集后独白分开校验。5292–5312 各结算 500 经验。
* `tasks[5293,5295,…,5311]` 一一指定位置、朝向和 3012–3021，`collection_stuffs` 为 show=2，距离 4、时长 3 秒、寿命 600 秒。
  `property_define/collect_entity/__init__.py:16,35`、`entity/npc/collect.py:332,393`、`task_service.py:1197` 对应
  CollectedEntity、collect_tag=1、extra_data.task_id、VPlayer、collector_num。仅向任务所属角色创建。
  `mining.py:271,437`、`imp_collect.py:12–33` 的 collect_in_task(eid)、rpc_abandon_collect([reason]) 对应
  rpc_start_show_collect_bar(str(no),eid)、rpc_cannot_collect(eid,msg)、rpc_hide_collect_bar()。
  `touch_pick_manager.py:273` 校验三维距离，`task_checker.py:119` 读取 need_collection_stuff_num[no]。
  `state_mining.py:61,86` 和 `sync_mining.py:17,28` 中的 Mining 28、MiningEnd 29 只向旁观者同步动作。
  服务端按单调时钟计时，未完成的采集在重登时重新创建，已完成的计数持久化。
* `adventure_finish[5313]` 为最终完成。rewards[58025] 的天机点数依赖未找到的 reward_money[58003,level]
  （`common/reward_pack/reward_pack.py:1184,1201`）。保留 5313 对话进度，暂不结算该任务或标记整条奇遇完成。
