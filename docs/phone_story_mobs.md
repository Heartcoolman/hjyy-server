# 玄沙舵手机联调，台服 63.1.1.79

- 手机在 15238 首击前未被索敌。81013、81015、81016 的位置同步只变朝向，81014 未发位置变化。15244 还剩 81026 时，多次点任务也没有接近玩家。
- tasks[15238,15256,15244] 的 special_monsters_no、pos 和 world 确认是场景 74 私有波次。monsters[81012–81020,81024–81026] 的 aggro_type=0、sight_range=15，原型 23108 的 200701 攻击半径为 4。billboard/monster.py:274 用类型 0 判断主动怪。
- common/ai_agents/server_nonavatar_agent.py:887,908 先用模板 run_move_speed，再取 model[model_id]，无值时 change_speed_with_move_mode 取 5。已核对 monsters_show 指向的 3431、3432、3433 在 model 与 model_all 均未填跑速。
- 本地只对以上三波的海船近战和精英使用既有警戒、追击、回位及攻击流程。限本人的可见任务实例。未还原围攻走位、联动或首领脚本，未改模板、玩家存档或奖励。待手机复测。
- 安卓副本拉开距离后，四怪的服务端位置已在攻击半径内，模型仍留在远处。tw_sync_events.json 的 ChangePos 为 0、FLAG_ALL|FLAG_INSTANT，sync/common/sync_change_pos.py:14 读取 pos 和 yaw 更新怪物物理位置。尝试在上述私有波次一次移动结束时校准，连续站桩攻击不重复校准。
