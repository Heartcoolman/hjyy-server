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
import math
import time

from hjyy.services import chapter_rules, cycled_tasks, day_play, guild as core, story_engine
from hjyy.storage import guild as store
from hjyy.sync.schema import View

LOOP_TASK_NOT_FINISHED = 110058


def _start(data, tw, now, choice, gid, bridge):
    # npc_func.py:32 uses button_1_params[0]. TaskService:1173 defaults
    # random_index to -1. loop_task[5].index spans sequences 7..10.
    number = cycled_tasks.GUILD_LOOP
    tid = str(number)
    if choice != -1 or data['guild']['gid'] != gid:
        return cycled_tasks.STATE
    if not cycled_tasks._level_ok(data, tw, number):
        return cycled_tasks.OPEN_LEVEL
    day = cycled_tasks._ordinal(tw, now)
    bag = data['cycled_tasks_data']
    entry = bag.get(tid)
    if entry and (entry['ring_task_no'] or entry['game_day'] > day):
        return cycled_tasks.STATE
    if not entry or entry['game_day'] < day:
        entry = dict(No=number, ID=tid, round=1, total_cnt=0, random_list=[],
                     random_result=-1, game_day=day)
    if entry['total_cnt'] >= cycled_tasks._limit(tw, number):
        return cycled_tasks.STATE
    loop = tw.get('loop_task', number)
    ring = entry['total_cnt'] % loop['loop_num_in_each_round'] + 1
    eligible = []
    for group in loop['index']:
        for first, last in group:
            for key in range(first, last + 1):
                row = tw.get('loop_task_sequence', key)
                if (row['sequence_no'] == loop['task_sequence_no']
                        and row['start_loop'] <= ring <= row['finish_loop']):
                    eligible.append(key)
    if len(eligible) != 1:
        raise day_play.Unsupported('unverified_guild_sequence')
    task = cycled_tasks._ring_task(tw, eligible[0], day_play.RANDOM, ring=ring)
    entry.update(last_play_timestamp=int(now), ring_task_no=task)
    bag[tid] = entry
    bridge(data, tid, task)
    return cycled_tasks.OK


async def start(session, name, choice, bridge):
    world, player = core.actor(session)
    if player is None:
        return
    tw = world.tw
    loop = tw.get('loop_task', cycled_tasks.GUILD_LOOP)
    async with core.guild_lock(world), day_play.owner(session, 'cycled_tasks_data', name) as owner:
        if owner is not player:
            return
        member = await world.app.db.chat(store.membership, session.char.id)
        if core.actor(session)[1] is not owner:
            return
        body = player.actor.body
        if (not member or member[0] != player.space_id or player.combat.dead
                or body.spaceno != loop['npc_space'] or not any(
                    math.dist(body.position, pos) <= chapter_rules.NPC_RADIUS
                    for pos in story_engine.npc_points(tw, body.spaceno, loop['npc_id']))):
            await session.reply('start_to_play_back', False, cycled_tasks.STATE)
            return
        now = time.time()
        gid = world.app.codec.wire(member[0])
        await day_play.transact(session, player, name, lambda data: day_play.refresh(data, tw, now),
                                lambda data: _start(data, tw, now, choice, gid, bridge),
                                lambda code, data: [('start_to_play_back', code == cycled_tasks.OK, code)])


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
