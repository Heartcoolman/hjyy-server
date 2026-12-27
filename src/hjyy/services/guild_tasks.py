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

guild_const_and_util:869,885,929 uses the guild force's cycle (70/71), not
force_richang_task. loop_task_sequence[205,206] starts a two-step chain.
rewards[59149] forces_value / force_contribution use -1 (current guild force,
inferred). forces_service:526 reads forces_score and forces_guest:146 reads
forces_num[fid][1]. Region advantage and territory selection remain unverified.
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
from hjyy.services.movement import movement_delivery
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.storage import guild as store
from hjyy.sync.schema import View

LOOP_TASK_NOT_FINISHED = 110058
FORCE_LOOPS = ('70', '71')
FORCE_REFRESH, FORCE_TAKEN, FORCE_CREATE, FORCE_ACTIVE = 110057, 110066, 110067, 116019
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

    return apply, core.reward_commit(world.tw, pid, member[0], tokens)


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


def _begin_force(state, tw, now):
    from . import chapter

    day = cycled_tasks._ordinal(tw, now)
    cycles = state['cycled_tasks_data']
    rings = cycles.get(str(cycled_tasks.GUILD_LOOP), {})
    if (rings.get('game_day') != day or rings.get('ring_task_no')
            or rings['total_cnt'] < cycled_tasks._limit(tw, cycled_tasks.GUILD_LOOP)):
        raise core.GuildError(LOOP_TASK_NOT_FINISHED)
    force = state['guild']['gid_force']
    cycle = tw.rows['forces_info'].get(force, {}).get('guild_force_task')
    tid = str(cycle)
    if tid not in FORCE_LOOPS:
        raise core.GuildError(FORCE_CREATE)
    previous = cycles.get(tid, {})
    if previous.get('ring_task_no'):
        raise core.GuildError(FORCE_ACTIVE)
    if previous.get('game_day', day) > day:
        raise core.GuildError(FORCE_REFRESH)
    count = previous['total_cnt'] if previous.get('game_day') == day else 0
    if count >= cycled_tasks._limit(tw, cycle):
        raise core.GuildError(FORCE_TAKEN)
    loop = tw.get('loop_task', cycle)
    (((sequence,),),) = loop['index']
    if tw.get('loop_task_sequence', sequence)['sequence_no'] != loop['task_sequence_no']:
        raise core.GuildError(FORCE_CREATE)
    number = cycled_tasks._ring_task(tw, sequence, day_play.RANDOM)
    cycles[tid] = dict(ID=tid, No=cycle, game_day=day, last_play_timestamp=int(now),
                       round=count + 1, total_cnt=count, random_result=sequence,
                       random_list=[sequence], ring_task_no=number)
    chapter.start_cycle(state, tid, number)


def _membership_check(world):
    def check(db, pid, saved):
        member = store.membership(db, pid)
        if (not member or world.app.codec.wire(member[0]) != saved['guild']['gid']
                or store.guild(db, member[0])['gid_force'] != saved['guild']['gid_force']):
            raise core.GuildError(FORCE_REFRESH)
    return check


async def take(session, name, args):
    world, player = core.actor(session)
    if player is None:
        return
    async with core.guild_lock(world), player.lock:
        if core.actor(session)[1] is not player:
            return
        code = core.OK
        if not core.ready(player):
            core.gap(session, name, 'schema_not_integrated')
            code = core.PARA
        elif await world.app.db.chat(store.membership, session.char.id) is None:
            code = core.NO_GUILD_DATA
        elif not player.actor.properties.has_root('cycled_tasks_data'):
            code = LOOP_TASK_NOT_FINISHED
        else:
            def change(state):
                _begin_force(state, world.tw, time.time())
                return b'guild_force_take'

            try:
                receipt = await world.change_locked(player, uuid4().hex, change,
                                                    extra_commit=_membership_check(world))
            except core.GuildError as error:
                code = error.code
            else:
                await world.app.db.delivered(receipt)
        await core._send_locked(world, player, name + '_back', code, {})


def _finish_force(state, tw, tid, body, now):
    from . import chapter

    entry, item = state['cycled_tasks_data'][tid], state['tasks_data'][tid]
    force = state['guild']['gid_force']
    row = tw.get('tasks', item['No'])
    if (not state['guild']['gid'] or tid not in FORCE_LOOPS
            or tw.get('forces_info', force).get('guild_force_task') != entry['No']
            or entry['game_day'] != cycled_tasks._ordinal(tw, now)
            or entry['total_cnt'] >= cycled_tasks._limit(tw, entry['No'])
            or entry['ring_task_no'] != item['No'] or not ring_ready(tw, item, row, body)):
        raise core.GuildError(FORCE_REFRESH)
    (((sequence,),),) = tw.get('loop_task', entry['No'])['index']
    first = tw.get('loop_task_sequence', sequence)['random_task_base']
    follow = row.get('post_task')
    if follow:
        if item['No'] not in first or len(follow) != 1 or not chapter._cycle_follow(tw, row, follow[0]):
            raise core.GuildError(FORCE_CREATE)
        entry['ring_task_no'] = follow[0]
        del state['tasks_data'][tid]
        chapter.start_cycle(state, tid, follow[0])
        return None
    if not any(item['No'] in tw.get('tasks', n)['post_task'] for n in first):
        raise core.GuildError(FORCE_CREATE)
    reward = tw.get('rewards', row['reward_table_no'])
    ((target, gain),), (recipient, contribution) = reward['forces_value'], reward['force_contribution']
    if target != -1 or recipient != -1:
        raise core.GuildError(FORCE_CREATE)
    scores = state['forces']['forces_score']
    scores[force] = scores.get(force, tw.get('forces_player_init', force)['new_value']) + gain
    state['forces']['forces_num'].setdefault(force, [0, 0])[1] += contribution
    entry.update(ring_task_no=0, total_cnt=entry['total_cnt'] + 1)
    chapter._remove_cycle(state, tid)
    return force, gain


async def force_action(world, player, name, tid, item, stuffs):
    """The chapter dispatcher holds player.lock. Never acquire the guild lock here."""
    from . import chapter

    number, session = item['No'], player.session
    if name == 'try_transfer_to_task_inst':
        # 11008 and 11010..14 have no task_npc_world. Only transfer to a public
        # map entrance. The private residence always requires apply_enter_space(gid).
        row = world.tw.get('tasks', number)
        dest = (row.get('find_space_no') or row.get('special_monsters_world')
                or row.get('event_npc_world') or row.get('task_npc_world'))
        if (not player.travel or not dest or row.get('parallel_universes')
                or world.tw.rows['scene_info'].get(dest, {}).get('space_type') != 0
                or world.visits.is_dungeon(dest)):
            return 'unsupported_cycle_destination'
        if player.actor.body.spaceno != dest:
            await chapter._teleport_locked(world, player, dest, reason='cycle_task')
        return
    if name == TALK:
        return await objective(world, player, name, tid, item, stuffs)
    if name not in ('finish_task', 'abandon_task'):
        return 'wrong_guild_force_objective'
    reward = None

    def change(state):
        nonlocal reward
        if name == 'abandon_task':
            if not world.tw.get('loop_task', int(tid)).get('give_up'):
                raise core.GuildError(FORCE_REFRESH)
            cycled_tasks.abandon_task(state, tid)
            chapter._remove_cycle(state, tid)
        else:
            reward = _finish_force(state, world.tw, tid, player.actor.body, time.time())
        return b'guild_force_action'

    try:
        receipt = await world.change_locked(player, uuid4().hex, change,
                                            extra_commit=_membership_check(world))
    except core.GuildError:
        return await chapter._failure(session, name, tid, number, chapter.STATE_ERROR)
    async with movement_delivery(session):
        await world.flush_owner(player)
        if name == 'abandon_task':
            await session.reply('abandon_task_back', True, 0, {'task_no': number}, False)
        else:
            await session.reply('finish_task_back', True, 0, {'task_no': number}, tid)
            if reward:
                await session.reply('rpc_force_score_changed', *reward)
                await session.reply('cycled_task_round_finish', tid, number)
    await world.app.db.delivered(receipt)


async def hand_from_bank(world, player, gid, slot, now):
    """11037. guild_bank_for_task:417,425,437,475 sends one owner_No slot.
    guild_bank_handler:150,181 gates by task, title and accumulated contribution.
    imp_guild_bank_client:63 merges the partial bank and forwards the result.
    """
    from . import b2_guild_force, chapter, p12_pvp_guild_gaps as bank

    tw, codec = world.tw, world.app.codec
    tid = str(cycled_tasks.GUILD_LOOP)
    item = player.actor.properties.snapshot_root('tasks_data', View.STORE).get(tid, {})
    number = item.get('No')
    if (number not in tw.get('guild_bank_conf', 1)['apply_task_list']
            or item.get('state') != chapter.DOING or item.get(rules.HAND_IN)
            or not item.get(NEED) or len(item[NEED]) != 1 or player.combat.dead
            or player.air.active or player.space_id != gid):
        raise core.GuildError(bank.LOCKED)
    row = tw.get('tasks', number)
    if not _near(tw, player.actor.body, row['receiver_space_id'], row['receiver_id']):
        raise core.GuildError(bank.LOCKED)
    (no, count), = item[NEED].items()
    kind = bank._item_type(tw, no)
    if type(slot) is not bytes:
        raise core.GuildError(bank.MISSING)
    held = sum(r['wrap_count'] for _, r in item_entries(
        player.actor.properties.snapshot_root(NORMAL_BAG, View.STORE)) if r['No'] == no)
    missing = count - held
    if missing <= 0:
        raise core.GuildError(bank.LOCKED)

    def hand(state):
        if (not cycled_tasks._valid_entry(state, tw, tid, now)
                or state['cycled_tasks_data'][tid]['ring_task_no'] != number
                or state['guild']['gid'] != codec.wire(gid)):
            raise core.GuildError(bank.LOCKED)
        if held and not task_materials.take(state, tw, {'normal_stuffs_num': {no: held}}, None):
            raise core.GuildError(bank.BAG_SHORT)
        refresh_materials(state)
        state['tasks_data'][tid].update({rules.HAND_IN: True, rules.NORMAL_HAND: True})
        return b'guild_bank_task'

    def withdraw(db, pid, saved):
        current, title, joined = bank._member(db, pid)
        if current != gid:
            raise core.GuildError(core.NEED_REFRESH)
        _, required, dkp = bank._bank_config(db, tw, gid, kind)
        power = tw.get('guild_op_permission', title).get('cangku_power')
        if (power is None or power < required
                or core._earned(b2_guild_force._load(db, gid), pid, joined) < dkp):
            raise core.GuildError(162495)
        left = missing
        for lot, owner, quantity in db.execute(
                'SELECT id,owner,quantity FROM p12_bank_lots '
                'WHERE gid=? AND kind=? AND item=? ORDER BY id', (gid, kind, no)).fetchall():
            if slot != bank._slot(codec, owner, no):
                continue
            used = min(left, quantity)
            if used == quantity:
                db.execute('DELETE FROM p12_bank_lots WHERE id=?', (lot,))
            else:
                db.execute('UPDATE p12_bank_lots SET quantity=quantity-? WHERE id=?', (used, lot))
            left -= used
            if not left:
                break
        if left:
            raise core.GuildError(bank.SHORT if left < missing else bank.MISSING)
        bank._bank_event(db, tw, gid, 'get', pid, no, missing, now)

    receipt = await world.change_locked(player, uuid4().hex, hand, extra_commit=withdraw)
    await chapter.notify_locked(world, player, receipt, tid, number, chapter.MODIFY, client=True,
                                keys=(rules.HAND_IN, rules.NORMAL_HAND, 'normal_stuffs_num'))
    return {'__cc_gid__': codec.wire(gid),
            '__cc_par_bank__': await world.app.db.chat(bank.bank_view, codec, tw, gid, [kind])}
