"""Guild rings 帮派任务 (loop_task[5]) and the force task request. server-only draft.

Evidence (63.1.1.79):
* loop_task[5]: five rings once a day for play_index[3], npc 10002 in scene
  10001, give_up 1; loop_task_sequence[7..10] name the ring tasks. A ring may
  chain over post_task. Each step pays its own tasks.reward_table_no
  (7004, the last escort step 11037 pays 7008).
* Objectives: talk_npc_no in find_space_no (TaskService.talk_with_other_npc,
  Task.has_talk_with_other_npc), event points (try_finish_task_event), owned
  special monster counters, and the 11037 hand-in: one option of
  normal_stuffs_no for the level band, requested through
  Task.normal_stuffs_num_need (task_checker.check_need_find_stuff).
* guild_activity_handler.guild_take_task sends rpc_guild_take_task() for members
  only; rpc_guild_take_task_back is ignored by the service, the task would arrive
  through the task system.
* guild_open_force_task calls it only after get_force_task_info (the task is
  forces_info[gid_force].guild_force_task) and check_force_task_available (the
  帮派 cycled task has reached its daily maximum), else it shows 110058.

Inferences: normal_stuffs_prop is a weight list; the next ring is taken at the
NPC again (start_to_play_cycled_task); abandoning a chain resumes at the first
unpaid step the same day, so no step is paid twice.

Gaps: selectable forces reference loop_task[70] or [71] via
forces_info.guild_force_task; the force cycle grant is not integrated.
guild_task rows 1..4 (choice tasks) have no verified assignment rule.
imp_guild.py:307 accepts rpc_guild_get_task_reward_back and forwards it to
G.service.guild, where no guild service handler defines it; it is never sent.
"""
import math
import random
import time
from uuid import uuid4

from hjyy.services import (chapter_rules as rules, cycled_tasks, day_play, guild as core,
                           guild_rewards, story_engine, task_materials)
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.storage import guild as store
from hjyy.sync.schema import View

LOOP_TASK_NOT_FINISHED = 110058
TALK, TALKED = 'talk_with_other_npc', 'has_talk_with_other_npc'
EVENT_CALL, HAND_CALL = 'try_finish_task_event', 'task_finish_hand_in_npc'
OBJECTIVES = (TALK, EVENT_CALL, HAND_CALL)
NEED = 'normal_stuffs_num_need'


def _near(tw, body, scene, npc_no):
    return body.spaceno == scene and any(
        math.dist(body.position, pos) <= rules.NPC_RADIUS
        for pos in story_engine.npc_points(tw, scene, npc_no))


def _at_event(tw, row, body):
    return (row.get('need_event_no') == row['event_npc_no']
            and story_engine.in_range_generic(tw, row, rules.EVENT, body.spaceno, body.position))


def refresh_materials(data):
    """Owned counts of the requested items; the client compares them with NEED."""
    item = data.get('tasks_data', {}).get(str(cycled_tasks.GUILD_LOOP))
    if not item or not item.get(NEED) or item.get(rules.HAND_IN):
        return
    held = dict.fromkeys(item[NEED], 0)
    for _, stack in item_entries(data.get(NORMAL_BAG, {})):
        if stack['No'] in held:
            held[stack['No']] += stack['wrap_count']
    item['normal_stuffs_num'] = held


def prepare_ring(data, tw, tid, pid):
    """Choose the requested items of a hand-in step when it is accepted."""
    item = data['tasks_data'][tid]
    row = tw.get('tasks', item['No'])
    if not row.get('normal_stuffs_no'):
        return
    level = data['base']['level']
    slots = [i for i, (low, high) in enumerate(row.get('normal_stuffs_by_level', ()))
             if low <= level <= high]
    if len(slots) != 1 or 'normal_stuffs_prop' not in row:
        raise day_play.Unsupported('unverified_guild_materials')
    numbers, amounts, weights = (row[key][slots[0]] for key in (
        'normal_stuffs_no', 'normal_stuffs_num', 'normal_stuffs_prop'))
    # Seeded, so taking the ring again the same day does not reroll the request.
    seed = f'{pid.hex()}:{data["cycled_tasks_data"][tid]["game_day"]}:{item["No"]}'
    choice = random.Random(seed).choices(range(len(numbers)), weights=weights)[0]
    item[NEED] = dict(zip(numbers[choice], amounts[choice], strict=True))
    refresh_materials(data)


def ring_ready(tw, item, row, body):
    """Every objective of one ring step has server evidence."""
    from .chapter import DOING

    if (row.get('task_type') != 3 or item.get('state') != DOING
            or any(row.get(key) for key in ('parallel_universes', 'need_stuffs_no',
                                            'need_collection_stuff_no'))):
        return False
    objectives = set(rules.requirements(tw, row))
    if objectives - {rules.KILLS, rules.EVENT, rules.HAND_IN}:
        return False
    talk = bool(row.get('talk_npc_no'))
    if talk and not item.get(TALKED):
        return False
    if row.get('normal_stuffs_no') and not item.get(rules.HAND_IN):
        return False
    if rules.KILLS in objectives and any(
            item.get(rules.KILLS, {}).get(no, 0) < count for no, count in rules.quotas(row).items()):
        return False
    if rules.EVENT in objectives and item.get(rules.EVENT) != 1 and not _at_event(tw, row, body):
        return False
    if row.get('finish_npc_no'):
        return _near(tw, body, row.get('task_npc_world'), row['finish_npc_no'])
    return talk or bool(objectives)


async def objective(world, player, name, tid, item, stuffs):
    """One of OBJECTIVES for the running ring. The caller holds player.lock."""
    from . import chapter

    session, body, tw = player.session, player.actor.body, world.tw
    number = item['No']
    row = tw.get('tasks', number)
    if item['state'] != chapter.DOING:
        return 'state_error'
    if player.air.active:
        return 'task_conditions'
    if name == TALK:
        if not row.get('talk_npc_no') or item.get(TALKED):
            return 'unrelated_action'
        if not _near(tw, body, row.get('find_space_no'), row['talk_npc_no']):
            return 'task_conditions'
        changes, keys = {TALKED: True}, (TALKED,)
    elif name == EVENT_CALL:
        if not row.get('event_npc_no') or item.get(rules.EVENT):
            return 'unrelated_action'
        if not _at_event(tw, row, body):
            return await chapter._failure(session, name, tid, number, rules.REQUIRED[rules.EVENT])
        changes, keys = {rules.EVENT: 1}, (rules.EVENT,)
    else:
        need = item.get(NEED)
        if not need or item.get(rules.HAND_IN):
            return 'unrelated_action'
        if not _near(tw, body, row.get('receiver_space_id'), row.get('receiver_id')):
            return 'task_conditions'
        targets = {'normal_stuffs_num': need}
        if type(stuffs) is not dict or not task_materials.take(
                player.actor.properties.snapshot(View.STORE), tw, targets, stuffs):
            return 'invalid_hand_in'
        changes = {rules.HAND_IN: True, rules.NORMAL_HAND: True}
        keys = (rules.HAND_IN, rules.NORMAL_HAND, 'normal_stuffs_num')

    def change(state):
        if name == HAND_CALL:
            if not task_materials.take(state, tw, targets, stuffs):
                raise day_play.Unsupported('hand_in_conflict')
            refresh_materials(state)
        state['tasks_data'][tid].update(changes)
        return b'guild_objective'

    receipt = await world.change_locked(player, uuid4().hex, change)
    await chapter.notify_locked(world, player, receipt, tid, number, chapter.MODIFY,
                                client=True, keys=keys)


async def ring_reward(world, player, row):
    """(apply(state), extra_commit) paying the step's rewards row, or None outside a guild."""
    pid = player.session.char.id
    member = await world.app.db.chat(store.membership, pid)
    if member is None:
        return None
    level = player.actor.properties.snapshot_root('base', View.STORE)['level']
    items, tokens = guild_rewards.roll(world.tw, row['reward_table_no'], level)
    bound = guild_rewards.can_bind(player)

    def apply(state):
        guild_rewards.apply(state, world.tw, items, tokens, bound=bound)

    return apply, guild_rewards.guild_commit(world.tw, pid, member[0], tokens)


def _start(data, tw, now, choice, gid, pid, bridge):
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
    # A chain step left by an abandon resumes; earlier steps were already paid.
    task = entry.get('chain_task') or cycled_tasks._ring_task(
        tw, eligible[0], day_play.RANDOM, ring=ring)
    entry.update(last_play_timestamp=int(now), ring_task_no=task)
    bag[tid] = entry
    bridge(data, tid, task)
    prepare_ring(data, tw, tid, pid)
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
                or not _near(tw, body, loop['npc_space'], loop['npc_id'])):
            await session.reply('start_to_play_back', False, cycled_tasks.STATE)
            return
        now = time.time()
        gid = world.app.codec.wire(member[0])
        await day_play.transact(session, player, name, lambda data: day_play.refresh(data, tw, now),
                                lambda data: _start(data, tw, now, choice, gid,
                                                    session.char.id, bridge),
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
