"""Guild force task 帮派势力任务 (rpc_guild_take_task). server-only draft.

Evidence (63.1.1.79):
* guild_activity_handler.guild_take_task sends rpc_guild_take_task() for members
  only; rpc_guild_take_task_back is ignored by the service, the task would arrive
  through the task system.
* guild_open_force_task calls it only after get_force_task_info (the task is
  forces_info[gid_force].guild_force_task) and check_force_task_available (the
  帮派 cycled task has reached its daily maximum), else it shows 110058.

Gaps: forces_info and the cycled-task system are not loaded or implemented, so no
member can have finished the prerequisite. The request is refused with 110058
and no task is granted. guild_task rows 1..4 (choice tasks) have no verified
assignment rule. imp_guild.py:307 accepts rpc_guild_get_task_reward_back and
forwards it to G.service.guild, where no guild service handler defines it; no
reward rule is verified, so it is never sent. Task integration belongs to main
control (imp_tasks).
"""
from hjyy.services import guild as core
from hjyy.storage import guild as store

LOOP_TASK_NOT_FINISHED = 110058


async def take(session, name, args):
    world, player = core.actor(session)
    if player is None:
        return
    method = name + '_back'
    async with core.guild_lock(world):
        if not core.ready(player):
            core.gap(session, name, 'schema_not_integrated')
            code = core.PARA
        elif await world.app.db.chat(store.membership, session.char.id) is None:
            code = core.NO_GUILD_DATA
        else:
            core.gap(session, name, 'cycled_task_system_and_forces_info_missing')
            code = LOOP_TASK_NOT_FINISHED
        await core.refuse(world, player, method, code)
