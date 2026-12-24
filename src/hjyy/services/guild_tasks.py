"""Guild force task 帮派势力任务 (rpc_guild_take_task). server-only draft.

Evidence (63.1.1.79):
* guild_activity_handler.guild_take_task sends rpc_guild_take_task() for members
  only; rpc_guild_take_task_back is ignored by the service, the task would arrive
  through the task system.
* guild_open_force_task calls it only after get_force_task_info (the task is
  forces_info[gid_force].guild_force_task) and check_force_task_available (the
  帮派 cycled task has reached its daily maximum), else it shows 110058.

loop_task[5] has one five-ring round for play_index[3]. Selectable forces
reference loop_task[70] or [71] via forces_info.guild_force_task. The force
cycle grant is not integrated. guild_task rows 1..4 (choice tasks) have no verified
assignment rule. imp_guild.py:307 accepts rpc_guild_get_task_reward_back and
forwards it to G.service.guild, where no guild service handler defines it; no
reward rule is verified, so it is never sent. Task integration belongs to main
control (imp_tasks).
"""
from hjyy.services import guild as core
from hjyy.storage import guild as store
from hjyy.sync.schema import View

LOOP_TASK_NOT_FINISHED = 110058


async def take(session, name, args):
    world, player = core.actor(session)
    if player is None:
        return
    method = name + '_back'
    async with core.guild_lock(world):
        if core.actor(session)[1] is not player:
            return
        if not core.ready(player):
            core.gap(session, name, 'schema_not_integrated')
            code = core.PARA
        elif await world.app.db.chat(store.membership, session.char.id) is None:
            code = core.NO_GUILD_DATA
        else:
            document = player.actor.properties
            bag = (document.snapshot_root('cycled_tasks_data', View.STORE)
                   if document.has_root('cycled_tasks_data') else {})
            loop = world.tw.get('loop_task', 5)
            limit = loop['loop_num_in_each_round'] * loop['cycle_max_num']
            if bag.get('5', {}).get('total_cnt', 0) < limit:
                code = LOOP_TASK_NOT_FINISHED
            else:
                core.gap(session, name, 'force_cycle_assignment_unverified')
                code = core.PARA
        await core.refuse(world, player, method, code)
